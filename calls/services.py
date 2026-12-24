"""Call queries, the call lifecycle and the monitoring (statistics) reports."""

import re

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, IntegerField, OuterRef, Q, Subquery, Value, prefetch_related_objects
from django.db.models.functions import Coalesce
from rest_framework.exceptions import NotFound

from calls.models import CallHistory, CallOutcome, CallStatus, CallType
from core import statistics
from core.exceptions import InvalidCallTransitionError
from core.permissions import Role, is_admin, is_staff
from core.utils import local_day_bounds, local_today, try_normalize_phone_number
from leads import services as lead_services
from leads.models import Lead, Pipeline


# Call queries and the call lifecycle.
#
# Every lifecycle function is idempotent: the app may resend any event
# (retries, offline replay) without creating duplicates or corrupting a call.
#
#     RINGING -> ANSWERED -> (end) -> FORM_PENDING (or DISCONNECTED) -> COMPLETED
#     RINGING -> (end: missed/rejected) -> FORM_PENDING (or MISSED/REJECTED) -> COMPLETED


# Read queries (scoped by role in one place)

def calls_for(user):
    """Admin: every call. Staff: only calls they handled."""
    queryset = CallHistory.objects.select_related("lead__pipeline", "staff")
    if is_admin(user):
        return queryset
    if is_staff(user):
        return queryset.filter(staff=user)
    return queryset.none()


def calls_for_lead(lead):
    """A customer's full call history (any staff member's calls)."""
    return CallHistory.objects.select_related("lead__pipeline", "staff").filter(lead=lead).order_by("-call_started_at")


def in_date_range(queryset, date_from=None, date_to=None):
    if date_from and date_to:
        start, end = local_day_bounds(date_from, date_to)
        return queryset.filter(call_started_at__gte=start, call_started_at__lt=end)
    if date_from:
        start, _ = local_day_bounds(date_from, date_from)
        return queryset.filter(call_started_at__gte=start)
    if date_to:
        _, end = local_day_bounds(date_to, date_to)
        return queryset.filter(call_started_at__lt=end)
    return queryset


def pending_follow_ups(queryset):
    """
    Calls whose follow-up is still open: a completed call that asked for a
    follow-up, with no newer completed call for the same customer.
    """
    newer = CallHistory.objects.filter(
        lead=OuterRef("lead"),
        call_status=CallStatus.COMPLETED,
        call_started_at__gt=OuterRef("call_started_at"),
    )
    return (
        queryset.filter(call_status=CallStatus.COMPLETED, follow_up_required=True, lead__isnull=False)
        .annotate(has_newer_call=Exists(newer))
        .filter(has_newer_call=False)
    )


def filter_calls(queryset, params, user):
    """Apply list filters. `params` has already been validated."""
    if params.get("status"):
        queryset = queryset.filter(call_status=params["status"])
    if params.get("outcome"):
        queryset = queryset.filter(call_outcome=params["outcome"])
    if params.get("result"):
        queryset = queryset.filter(call_result=params["result"])
    if params.get("call_type"):
        queryset = queryset.filter(call_type=params["call_type"])
    if params.get("staff") and is_admin(user):
        queryset = queryset.filter(staff_id=params["staff"])
    if params.get("lead"):
        queryset = queryset.filter(lead_id=params["lead"])
    if params.get("phone"):
        queryset = queryset.filter(phone_number=params["phone"])
    queryset = in_date_range(queryset, params.get("date_from"), params.get("date_to"))

    follow_up = params.get("follow_up")
    if follow_up:
        queryset = pending_follow_ups(queryset)
        today = local_today()
        if follow_up == "overdue":
            queryset = queryset.filter(follow_up_date__lt=today)
        elif follow_up == "today":
            queryset = queryset.filter(follow_up_date=today)
        elif follow_up == "upcoming":
            queryset = queryset.filter(follow_up_date__gt=today)
        queryset = queryset.order_by("follow_up_date", "-call_started_at")
    if params.get("per_number"):
        queryset = latest_call_per_number(queryset)
    return queryset


def latest_call_per_number(queryset):
    """
    Keep only the newest call of each phone number in `queryset`, annotated
    with `number_call_count` (how many calls in `queryset` came from that
    number). Calls with a hidden number cannot be grouped and stay one row
    each. Display only: every call is still its own stored record.
    """
    same_number = queryset.filter(phone_number=OuterRef("phone_number"))
    newest = same_number.order_by("-call_started_at", "-pk").values("pk")[:1]
    count = same_number.order_by().values("phone_number").annotate(n=Count("pk")).values("n")
    return queryset.annotate(
        number_call_count=Coalesce(Subquery(count, output_field=IntegerField()), Value(1))
    ).filter(Q(phone_number__isnull=True) | Q(pk=Subquery(newest)))


# Lifecycle

# How far along the workflow each status is. Events for an earlier stage are
# ignored (no-op), which makes repeated or late events harmless.
STAGE = {
    CallStatus.RINGING: 0,
    CallStatus.ANSWERED: 1,
    CallStatus.DISCONNECTED: 2,
    CallStatus.MISSED: 2,
    CallStatus.REJECTED: 2,
    CallStatus.FORM_PENDING: 3,
    CallStatus.COMPLETED: 4,
}

ENDED_STATUS = {
    CallOutcome.ANSWERED: CallStatus.DISCONNECTED,
    CallOutcome.MISSED: CallStatus.MISSED,
    CallOutcome.REJECTED: CallStatus.REJECTED,
}

# Statuses from which the post-call form may be submitted (including during the call).
COMPLETABLE = {
    CallStatus.RINGING,
    CallStatus.ANSWERED,
    CallStatus.FORM_PENDING,
    CallStatus.DISCONNECTED,
    CallStatus.MISSED,
    CallStatus.REJECTED,
}


def _stored_phone(raw):
    """Normalized number, or the cleaned raw value if it cannot be normalized."""
    if raw is None or not str(raw).strip():
        return None
    normalized = try_normalize_phone_number(raw)
    if normalized:
        return normalized
    cleaned = re.sub(r"[^\d+]", "", str(raw))[:16]
    return cleaned or None


def _locked(call):
    return CallHistory.objects.select_for_update().get(pk=call.pk)


def caller_details_lookup(call):
    """
    Who is on this call, for the popup during the call.

    The customer linked to the call if there is one (with its call summary),
    otherwise a lookup by the call's number. Same shape as
    `lead_services.find_customer_by_phone`.
    """
    if call.lead_id:
        lead = (
            lead_services.with_other_details(
                lead_services.with_summary(Lead.objects.select_related("pipeline").filter(pk=call.lead_id))
            )
            .first()
        )
        if lead is not None:
            return {"status": lead_services.EXISTING_USER, "phone": lead.normalized_phone, "leads": [lead]}
    normalized = try_normalize_phone_number(call.phone_number) if call.phone_number else None
    lookup = lead_services.find_customer_by_phone(normalized)
    if lookup["status"] == lead_services.EXISTING_USER:
        prefetch_related_objects(lookup["leads"], "other_details")
    return lookup


def start_call(user, unique_call_id, phone_number, call_started_at, call_type=CallType.INCOMING):
    """
    Record a new call (RINGING) and look up the caller.

    Returns (call, created, lookup). Sending the same unique_call_id again
    returns the existing call with created=False.
    """
    phone = _stored_phone(phone_number)
    normalized = try_normalize_phone_number(phone) if phone else None
    lookup = lead_services.find_customer_by_phone(normalized)

    existing = CallHistory.objects.filter(unique_call_id=unique_call_id).first()
    if existing is None:
        auto_lead = lookup["leads"][0] if lookup["status"] == lead_services.EXISTING_USER else None
        try:
            with transaction.atomic():
                call = CallHistory.objects.create(
                    unique_call_id=unique_call_id,
                    phone_number=phone,
                    staff=user,
                    call_type=call_type,
                    call_status=CallStatus.RINGING,
                    call_started_at=call_started_at,
                    lead=auto_lead,
                )
            return call, True, lookup
        except IntegrityError:
            # Two identical requests at the same moment: the other one won.
            existing = CallHistory.objects.get(unique_call_id=unique_call_id)

    if existing.staff_id != user.id:
        raise NotFound()
    return existing, False, lookup


@transaction.atomic
def answer_call(call, call_answered_at):
    call = _locked(call)
    if call.call_status == CallStatus.RINGING:
        call.call_answered_at = call_answered_at
        call.call_status = CallStatus.ANSWERED
        call.save(update_fields=["call_answered_at", "call_status", "updated_at"])
    elif call.call_status == CallStatus.COMPLETED and call.call_answered_at is None and call.call_ended_at is None:
        # Saved while still ringing: still record when the call was answered.
        call.call_answered_at = call_answered_at
        call.save(update_fields=["call_answered_at", "updated_at"])
    # Already answered or later: repeated/late event, nothing to change.
    return call


@transaction.atomic
def end_call(call, call_ended_at, outcome, duration=None, form_required=True):
    """
    Record how the call ended. Duration comes from the device call log when
    sent (most reliable); otherwise from the answer and end times.
    """
    call = _locked(call)
    if call.call_status == CallStatus.COMPLETED:
        # Saved during the call: record end time, outcome and duration once,
        # keeping COMPLETED so staff are not asked to fill the form again.
        if call.call_ended_at is not None:
            return call
    elif STAGE[call.call_status] >= 2:
        return call  # already ended: repeated event

    was_answered = call.call_status == CallStatus.ANSWERED or (
        call.call_status == CallStatus.COMPLETED and call.call_answered_at is not None
    )
    if was_answered and outcome != CallOutcome.ANSWERED:
        raise InvalidCallTransitionError("An answered call cannot end as missed or rejected.")

    if duration is None:
        if outcome == CallOutcome.ANSWERED and call.call_answered_at:
            duration = max(0, int((call_ended_at - call.call_answered_at).total_seconds()))
        else:
            duration = 0
    if outcome != CallOutcome.ANSWERED:
        duration = 0

    call.call_ended_at = call_ended_at
    call.call_outcome = outcome
    call.duration = duration
    if call.call_status != CallStatus.COMPLETED:
        call.call_status = CallStatus.FORM_PENDING if form_required else ENDED_STATUS[outcome]
    call.save(update_fields=["call_ended_at", "call_outcome", "duration", "call_status", "updated_at"])
    return call


@transaction.atomic
def complete_call(call, data, user):
    """
    Save the post-call form in one transaction: create the lead if new (or
    apply `lead_update` to a known one, with the usual field rules), link it,
    and store notes, result and follow-up. Of the calls, only this one changes.
    """
    call = _locked(call)
    if call.call_status == CallStatus.COMPLETED:
        return call  # retry of a form that was already saved
    if call.call_status not in COMPLETABLE:
        raise InvalidCallTransitionError("This call cannot be completed in its current state.")

    if data.get("lead") is not None:
        lead = data["lead"]
        if data.get("lead_update"):
            changes = dict(data["lead_update"])
            expected = changes.pop("updated_at")
            lead = lead_services.update_customer(lead.pk, changes, user, expected)
    else:
        new_lead = dict(data["new_lead"])
        confirm = new_lead.pop("confirm_shared_phone", False)
        if not new_lead.get("phone"):
            new_lead["phone"] = call.phone_number
        lead = lead_services.create_customer(new_lead, user=user, confirm_shared_phone=confirm)

    call.lead = lead
    if lead.normalized_phone and not try_normalize_phone_number(call.phone_number or ""):
        # The device gave no usable number; the form supplied one.
        call.phone_number = lead.normalized_phone
    call.notes = data.get("notes", "")
    call.call_result = data["call_result"]
    call.follow_up_required = data.get("follow_up_required", False)
    call.follow_up_date = data.get("follow_up_date") if call.follow_up_required else None
    call.call_status = CallStatus.COMPLETED
    call.save()
    return call


# Monitoring reports for the statistics endpoints.
#
# This module decides WHAT to count (whose calls, which dates). The counting
# itself is done by core/statistics.py.


User = get_user_model()


def get_call_statistics(user, date_from, date_to):
    """Totals. Admin: every call. Staff: only their own calls."""
    calls = in_date_range(calls_for(user), date_from, date_to)
    return statistics.aggregate_calls(calls)


def get_call_timeline(user, date_from, date_to, group="day"):
    """Totals per day or month. Admin: every call. Staff: only their own calls."""
    calls = in_date_range(calls_for(user), date_from, date_to)
    return statistics.calls_per_period(calls, group)


def get_staff_call_statistics(date_from, date_to):
    """Per staff member (Admin report), including staff with no calls."""
    start, end = local_day_bounds(date_from, date_to)
    return statistics.aggregate_calls_per_user(User.objects.filter(role=Role.STAFF), start, end)


def get_pipeline_statistics():
    """Customers per pipeline (Admin report), including empty pipelines."""
    return statistics.leads_per_pipeline(Pipeline.objects.all())
