"""
Statistics calculated from CallHistory and Lead. There is no statistics table.

These functions only aggregate the querysets they are given. Deciding whose
calls and which dates to count is done by calls/services.py.
Each function runs a single query.
"""

from django.db.models import Q, Avg, Count
from django.db.models.functions import TruncDate, TruncMonth
from django.utils import timezone

from calls.models import CallOutcome, CallStatus, CallType


def call_count_expressions(prefix="", extra=None):
    """
    Count/Avg expressions for call totals.

    `prefix` is "calls__" when counting from User; `extra` is an additional
    filter (e.g. the date range) applied to every count.
    """
    base = extra if extra is not None else Q()

    def q(**kwargs):
        return base & Q(**{f"{prefix}{key}": value for key, value in kwargs.items()})

    field = f"{prefix}id" if prefix else "id"
    return {
        "total": Count(field, filter=q(id__isnull=False)),
        "incoming": Count(field, filter=q(call_type=CallType.INCOMING)),
        "outgoing": Count(field, filter=q(call_type=CallType.OUTGOING)),
        "answered": Count(field, filter=q(call_outcome=CallOutcome.ANSWERED)),
        "missed": Count(field, filter=q(call_outcome=CallOutcome.MISSED)),
        "rejected": Count(field, filter=q(call_outcome=CallOutcome.REJECTED)),
        "completed_forms": Count(field, filter=q(call_status=CallStatus.COMPLETED)),
        "pending_forms": Count(field, filter=q(call_status=CallStatus.FORM_PENDING)),
        "avg_duration": Avg(f"{prefix}duration", filter=q(call_outcome=CallOutcome.ANSWERED)),
    }


def _round_avg(row):
    row["avg_duration"] = round(row["avg_duration"] or 0, 1)
    return row


def aggregate_calls(calls):
    """Totals for a call queryset."""
    return _round_avg(calls.aggregate(**call_count_expressions()))


def aggregate_calls_per_user(users, start, end):
    """Totals per user for calls started in [start, end). Users with no calls get zeros."""
    in_range = Q(calls__call_started_at__gte=start, calls__call_started_at__lt=end)
    rows = (
        users.values("id", "name", "username", "is_active")
        .annotate(**call_count_expressions("calls__", extra=in_range))
        .order_by("-total", "name")
    )
    return [_round_avg({"staff_id": row.pop("id"), **row}) for row in rows]


def leads_per_pipeline(pipelines):
    """Customers per pipeline, including pipelines with none. Largest first."""
    rows = pipelines.order_by().values("id", "name").annotate(lead_count=Count("leads")).order_by("-lead_count", "name")
    return [{"pipeline": row["id"], "label": row["name"], "lead_count": row["lead_count"]} for row in rows]


def calls_per_period(calls, group="day"):
    """Call totals per local day ("YYYY-MM-DD") or month ("YYYY-MM")."""
    trunc = TruncMonth if group == "month" else TruncDate
    rows = (
        calls.order_by()
        .annotate(period=trunc("call_started_at", tzinfo=timezone.get_current_timezone()))
        .values("period")
        .annotate(**call_count_expressions())
        .order_by("period")
    )
    result = []
    for row in rows:
        period = row["period"]
        if hasattr(period, "date"):
            period = period.date()
        row["period"] = period.isoformat()[:7] if group == "month" else period.isoformat()
        result.append(_round_avg(row))
    return result
