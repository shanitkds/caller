"""
Customer (lead) queries and business rules.

Read queries add call-summary fields with subqueries, so lists never run one
query per customer.
"""

from django.db import transaction
from django.db.models import ProtectedError, Q, Count, IntegerField, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce

from calls.models import CallHistory, CallStatus
from core.exceptions import (
    DefaultPipelineError,
    FieldNotEditableError,
    LeadModifiedError,
    PhoneAlreadyExistsError,
    PipelineInUseError,
)
from core.permissions import can_edit_lead_field, is_admin_or_staff
from core.utils import normalize_phone_number, phone_search_digits
from leads.models import Lead, LeadOtherDetail, Pipeline


NEW_USER = "NEW_USER"
EXISTING_USER = "EXISTING_USER"
MULTIPLE_MATCHES = "MULTIPLE_MATCHES"


# Read queries

def leads_for(user):
    """Every Admin and Staff user can see every customer (agreed business rule)."""
    if is_admin_or_staff(user):
        return Lead.objects.select_related("pipeline")
    return Lead.objects.none()


def with_other_details(queryset):
    """Prefetch key-value extra details for detail/popup views (keeps list queries light)."""
    return queryset.prefetch_related("other_details")


def with_summary(queryset):
    """
    Add total_calls, last_call_at, last_call_result and pending_follow_up_date.

    The pending follow-up is the follow-up date asked for on the customer's most
    recent completed call (a newer completed call replaces it). It may be in
    the past, which means it is overdue.
    """
    calls = CallHistory.objects.filter(lead=OuterRef("pk"))
    latest_call = calls.order_by("-call_started_at")
    latest_completed = calls.filter(call_status=CallStatus.COMPLETED).order_by("-call_started_at")
    call_count = calls.order_by().values("lead").annotate(c=Count("id")).values("c")
    return queryset.annotate(
        total_calls=Coalesce(Subquery(call_count, output_field=IntegerField()), Value(0)),
        last_call_at=Subquery(latest_call.values("call_started_at")[:1]),
        last_call_result=Subquery(latest_completed.values("call_result")[:1]),
        pending_follow_up_date=Subquery(latest_completed.values("follow_up_date")[:1]),
    )


def filter_leads(queryset, params):
    """Apply list filters. `params` has already been validated."""
    search = params.get("search")
    if search:
        condition = Q(name__icontains=search) | Q(location__icontains=search)
        digits = phone_search_digits(search)
        if len(digits) >= 3:
            condition |= Q(normalized_phone__contains=digits)
        queryset = queryset.filter(condition)
    if params.get("phone"):
        queryset = queryset.filter(normalized_phone=params["phone"])
    if params.get("pipeline"):
        queryset = queryset.filter(pipeline_id=params["pipeline"])
    if params.get("location"):
        queryset = queryset.filter(location__icontains=params["location"])
    return queryset


def leads_by_phone(normalized_phone, limit=10):
    """Customers on one number, newest first. Uses the normalized_phone index."""
    if not normalized_phone:
        return []
    queryset = (
        Lead.objects.filter(normalized_phone=normalized_phone)
        .select_related("pipeline")
        .only(
            "id", "name", "phone", "normalized_phone", "address", "location", "updated_at",
            "pipeline__id", "pipeline__name", "pipeline__is_default",
        )
    )
    return list(with_summary(queryset).order_by("-updated_at")[:limit])


def find_customer_by_phone(normalized_phone):
    """
    Look up customers on a number.

    Returns {"status": NEW_USER | EXISTING_USER | MULTIPLE_MATCHES,
             "phone": the normalized number or None, "leads": [Lead, ...]}.
    """
    leads = leads_by_phone(normalized_phone) if normalized_phone else []
    if not leads:
        status = NEW_USER
    elif len(leads) == 1:
        status = EXISTING_USER
    else:
        status = MULTIPLE_MATCHES
    return {"status": status, "phone": normalized_phone, "leads": leads}


# Changes

def _match_summary(lead):
    return {
        "id": lead.id,
        "name": lead.name,
        "location": lead.location,
        "pipeline": lead.pipeline_id,
        "pipeline_label": lead.pipeline.name,
    }


def _normalize_other_details(items):
    """Trim and normalize a validated list of key-value detail dicts."""
    result = []
    for item in items:
        key = " ".join(item["key"].split())
        value = item["value"].strip()
        result.append({"key": key, "value": value})
    return result


def sync_other_details(lead, items):
    """
    Sync a customer's extra key-value details to match `items` (atomic helper).

    - Deletes rows whose key is no longer present.
    - Updates rows whose value or key casing changed (preserving id & created_at).
    - Creates newly added rows.
    Returns True if anything actually changed.
    """
    normalized = _normalize_other_details(items)
    existing_by_key = {row.key.lower(): row for row in LeadOtherDetail.objects.filter(lead=lead)}
    incoming_keys = set()
    changed = False
    to_create = []
    to_update = []

    for item in normalized:
        lowered = item["key"].lower()
        incoming_keys.add(lowered)
        existing = existing_by_key.get(lowered)
        if existing is None:
            to_create.append(LeadOtherDetail(lead=lead, key=item["key"], value=item["value"]))
        elif existing.key != item["key"] or existing.value != item["value"]:
            existing.key = item["key"]
            existing.value = item["value"]
            to_update.append(existing)

    to_delete_ids = [row.id for lowered, row in existing_by_key.items() if lowered not in incoming_keys]
    if to_delete_ids:
        LeadOtherDetail.objects.filter(pk__in=to_delete_ids).delete()
        changed = True
    if to_update:
        LeadOtherDetail.objects.bulk_update(to_update, ["key", "value"])
        changed = True
    if to_create:
        LeadOtherDetail.objects.bulk_create(to_create)
        changed = True
    return changed


@transaction.atomic
def create_customer(data, user=None, confirm_shared_phone=False):
    """
    Create a customer. If the number already belongs to someone, refuse unless
    the caller confirms this is another person on a shared (family) number.
    """
    data = dict(data)
    other_details = data.pop("other_details", None)
    normalized = normalize_phone_number(data["phone"])
    existing = list(
        Lead.objects.filter(normalized_phone=normalized).select_related("pipeline").order_by("-updated_at")[:10]
    )
    if existing and not confirm_shared_phone:
        raise PhoneAlreadyExistsError(details={"matches": [_match_summary(lead) for lead in existing]})
    lead = Lead.objects.create(normalized_phone=normalized, **data)
    if other_details:
        sync_other_details(lead, other_details)
    return lead


@transaction.atomic
def update_customer(lead_id, data, user, expected_updated_at):
    """
    Update a customer safely:
    - refuse if someone else saved it since the client read it (409),
    - refuse fields this user may not change (403),
    - re-normalize the phone if it changes,
    - sync `other_details` only when provided in `data`.
    """
    lead = Lead.objects.select_for_update().get(pk=lead_id)
    if lead.updated_at != expected_updated_at:
        raise LeadModifiedError(details={"current_updated_at": lead.updated_at.isoformat()})

    data = dict(data)
    has_other_details = "other_details" in data
    other_details = data.pop("other_details", None)

    if "phone" in data:
        data["normalized_phone"] = normalize_phone_number(data["phone"])
        if data["normalized_phone"] == lead.normalized_phone:
            # Same number, maybe written differently: not a real change.
            data.pop("phone")
            data.pop("normalized_phone")

    changed = {field: value for field, value in data.items() if getattr(lead, field) != value}
    checked = {field for field in changed if field != "normalized_phone"}
    if has_other_details:
        checked.add("other_details")
    blocked = sorted(field for field in checked if not can_edit_lead_field(user, field, lead))
    if blocked:
        raise FieldNotEditableError(details={"fields": blocked})

    details_changed = False
    if has_other_details:
        details_changed = sync_other_details(lead, other_details or [])

    if changed:
        for field, value in changed.items():
            setattr(lead, field, value)
        lead.save()
    elif details_changed:
        # Bump updated_at so optimistic locking catches concurrent edits to other_details.
        lead.save(update_fields=["updated_at"])
    return lead


# Pipelines (Admin manages them; everyone can read them)

def pipelines_with_counts():
    """Every pipeline with its number of customers, default first, then by name."""
    return Pipeline.objects.annotate(lead_count=Count("leads")).order_by("-is_default", "name")


def create_pipeline(name):
    return Pipeline.objects.create(name=name)


def rename_pipeline(pipeline, name):
    if pipeline.name != name:
        pipeline.name = name
        pipeline.save(update_fields=["name", "updated_at"])
    return pipeline


@transaction.atomic
def delete_pipeline(pipeline_id):
    """
    Delete a pipeline that no customer uses. The default pipeline is never
    deleted, and a pipeline with customers is refused (their pipeline would be lost).
    """
    pipeline = Pipeline.objects.select_for_update().get(pk=pipeline_id)
    if pipeline.is_default:
        raise DefaultPipelineError()
    lead_count = Lead.objects.filter(pipeline=pipeline).count()
    if lead_count:
        raise PipelineInUseError(details={"lead_count": lead_count})
    try:
        pipeline.delete()
    except ProtectedError:
        # A customer was given this pipeline at the same moment.
        raise PipelineInUseError(details={"lead_count": Lead.objects.filter(pipeline_id=pipeline_id).count()})
