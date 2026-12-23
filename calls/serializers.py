"""Serializers for calls: call records, lifecycle inputs, caller lookup and statistics queries."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import serializers

from calls.models import CallHistory, CallOutcome, CallResult, CallStatus, CallType
from core.utils import PhoneField, local_today
from core.views import StrictFieldsMixin
from leads.models import Lead, Pipeline
from leads.serializers import (
    LeadDetailSerializer,
    LeadMatchSerializer,
    LeadOtherDetailInputSerializer,
    validate_unique_other_details,
)
from leads.services import EXISTING_USER, MULTIPLE_MATCHES


User = get_user_model()

# Device clocks drift; allow timestamps a little in the future.
CLOCK_TOLERANCE = timedelta(minutes=5)


def _not_in_future(value):
    if value > timezone.now() + CLOCK_TOLERANCE:
        raise serializers.ValidationError("This time is in the future.")
    return value


class StaffMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "name"]


class LeadMiniSerializer(serializers.ModelSerializer):
    pipeline_label = serializers.CharField(source="pipeline.name", read_only=True)

    class Meta:
        model = Lead
        fields = ["id", "name", "location", "pipeline", "pipeline_label"]


class CallHistorySerializer(serializers.ModelSerializer):
    staff = StaffMiniSerializer(read_only=True)
    lead = LeadMiniSerializer(read_only=True)

    class Meta:
        model = CallHistory
        fields = [
            "id",
            "unique_call_id",
            "lead",
            "phone_number",
            "staff",
            "call_type",
            "call_status",
            "call_outcome",
            "call_started_at",
            "call_answered_at",
            "call_ended_at",
            "duration",
            "notes",
            "call_result",
            "follow_up_required",
            "follow_up_date",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class CallPerNumberSerializer(CallHistorySerializer):
    """A call in a `per_number` list: the newest call of its number."""

    number_call_count = serializers.IntegerField(
        read_only=True, help_text="Calls from this number that match the list filters."
    )

    class Meta(CallHistorySerializer.Meta):
        fields = [*CallHistorySerializer.Meta.fields, "number_call_count"]
        read_only_fields = fields


class CallStartSerializer(StrictFieldsMixin, serializers.Serializer):
    unique_call_id = serializers.UUIDField()
    phone_number = serializers.CharField(max_length=25, required=False, allow_null=True, allow_blank=True)
    call_started_at = serializers.DateTimeField(validators=[_not_in_future])
    call_type = serializers.ChoiceField(choices=CallType.choices, default=CallType.INCOMING)


class CallAnswerSerializer(StrictFieldsMixin, serializers.Serializer):
    call_answered_at = serializers.DateTimeField(validators=[_not_in_future])

    def validate_call_answered_at(self, value):
        call = self.context["call"]
        if value < call.call_started_at - CLOCK_TOLERANCE:
            raise serializers.ValidationError("The answer time is before the call started.")
        return value


class CallEndSerializer(StrictFieldsMixin, serializers.Serializer):
    call_ended_at = serializers.DateTimeField(validators=[_not_in_future])
    outcome = serializers.ChoiceField(choices=CallOutcome.choices)
    duration = serializers.IntegerField(min_value=0, max_value=24 * 60 * 60, required=False, allow_null=True)
    form_required = serializers.BooleanField(default=True)

    def validate_call_ended_at(self, value):
        call = self.context["call"]
        if value < call.call_started_at - CLOCK_TOLERANCE:
            raise serializers.ValidationError("The end time is before the call started.")
        return value


class NewLeadSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    phone = PhoneField(required=False, allow_blank=True, help_text="Defaults to the caller's number.")
    address = serializers.CharField(required=False, allow_blank=True, default="")
    location = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    pipeline = serializers.PrimaryKeyRelatedField(
        queryset=Pipeline.objects.all(), required=False, help_text="Pipeline id. Defaults to the default pipeline."
    )
    confirm_shared_phone = serializers.BooleanField(default=False)
    other_details = LeadOtherDetailInputSerializer(many=True, required=False, default=list)

    def validate_other_details(self, value):
        return validate_unique_other_details(value)


class LeadUpdateInCallSerializer(StrictFieldsMixin, serializers.Serializer):
    """
    Changes to a known customer's details, saved with the post-call form.
    Send only changed fields plus the `updated_at` last read (409 LEAD_MODIFIED
    if someone saved in between). The phone is changed on the customer screen.
    """

    name = serializers.CharField(max_length=150, required=False)
    address = serializers.CharField(required=False, allow_blank=True)
    location = serializers.CharField(max_length=120, required=False, allow_blank=True)
    pipeline = serializers.PrimaryKeyRelatedField(queryset=Pipeline.objects.all(), required=False)
    other_details = LeadOtherDetailInputSerializer(many=True, required=False)
    updated_at = serializers.DateTimeField()

    def validate_other_details(self, value):
        return validate_unique_other_details(value)

    def to_internal_value(self, data):
        # StrictFieldsMixin only sees the top level, so check this nested object here.
        if isinstance(data, dict):
            unknown = sorted(set(data) - set(self.fields))
            if unknown:
                raise serializers.ValidationError({name: ["This field is not allowed."] for name in unknown})
        return super().to_internal_value(data)


class CallCompleteSerializer(StrictFieldsMixin, serializers.Serializer):
    """
    The post-call form. Send `lead_id` for a known customer (optionally with
    `lead_update` to fill in or correct their details), or `new_lead`.
    """

    lead_id = serializers.IntegerField(required=False, allow_null=True)
    lead_update = LeadUpdateInCallSerializer(required=False, allow_null=True)
    new_lead = NewLeadSerializer(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True, default="", max_length=5000)
    call_result = serializers.ChoiceField(choices=CallResult.choices)
    follow_up_required = serializers.BooleanField(default=False)
    follow_up_date = serializers.DateField(required=False, allow_null=True)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        lead_id = attrs.pop("lead_id", None)
        new_lead = attrs.get("new_lead")

        if (lead_id is None) == (not new_lead):
            raise serializers.ValidationError({"lead_id": ["Send either lead_id or new_lead (exactly one)."]})
        if lead_id is not None:
            lead = Lead.objects.filter(pk=lead_id).first()
            if lead is None:
                raise serializers.ValidationError({"lead_id": ["Customer not found."]})
            attrs["lead"] = lead
        if attrs.get("lead_update") and lead_id is None:
            raise serializers.ValidationError({"lead_update": ["Only allowed together with lead_id."]})

        if attrs["call_result"] == CallResult.FOLLOW_UP_REQUIRED:
            attrs["follow_up_required"] = True
        if attrs["follow_up_required"]:
            follow_up_date = attrs.get("follow_up_date")
            if follow_up_date is None:
                raise serializers.ValidationError({"follow_up_date": ["Required when a follow-up is needed."]})
            if follow_up_date < local_today():
                raise serializers.ValidationError({"follow_up_date": ["Cannot be in the past."]})
        else:
            attrs["follow_up_date"] = None
        return attrs


FOLLOW_UP_FILTERS = [("pending", "Pending"), ("overdue", "Overdue"), ("today", "Today"), ("upcoming", "Upcoming")]


class CallListQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=CallStatus.choices, required=False)
    outcome = serializers.ChoiceField(choices=CallOutcome.choices, required=False)
    result = serializers.ChoiceField(choices=CallResult.choices, required=False)
    call_type = serializers.ChoiceField(choices=CallType.choices, required=False)
    staff = serializers.IntegerField(required=False, min_value=1)
    lead = serializers.IntegerField(required=False, min_value=1)
    phone = PhoneField(required=False)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    follow_up = serializers.ChoiceField(choices=FOLLOW_UP_FILTERS, required=False)
    per_number = serializers.BooleanField(
        required=False, default=False, help_text="One row per phone number: its newest call, with number_call_count."
    )

    def validate(self, attrs):
        if attrs.get("date_from") and attrs.get("date_to") and attrs["date_from"] > attrs["date_to"]:
            raise serializers.ValidationError({"date_from": ["Must be on or before date_to."]})
        return attrs


# Caller lookup

class CallLookupSerializer(serializers.Serializer):
    """Query string of GET /api/caller/lookup/?phone=..."""

    phone = PhoneField()


def lookup_payload(lookup, context=None):
    """
    The lookup response in one of three shapes:

    {"status": "EXISTING_USER", "phone": "...", "customer": {...}}
    {"status": "NEW_USER", "phone": "..."}
    {"status": "MULTIPLE_MATCHES", "phone": "...", "results": [{...}, ...]}
    """
    payload = {"status": lookup["status"], "phone": lookup["phone"]}
    if lookup["status"] == EXISTING_USER:
        payload["customer"] = LeadMatchSerializer(lookup["leads"][0], context=context).data
    elif lookup["status"] == MULTIPLE_MATCHES:
        payload["results"] = LeadMatchSerializer(lookup["leads"], many=True, context=context).data
    return payload


def caller_details_payload(call, lookup):
    """
    The caller-details popup, sent over the WebSocket and by
    GET /calls/{id}/caller-details/:

    {"type": "caller_details", "call_id": "...", "status": ..., "phone": ...,
     "customer": {...full details...}}  or  "results": [{...}, ...]
    """
    payload = {
        "type": "caller_details",
        "call_id": str(call.unique_call_id),
        "status": lookup["status"],
        "phone": lookup["phone"],
    }
    if lookup["status"] == EXISTING_USER:
        payload["customer"] = LeadDetailSerializer(lookup["leads"][0]).data
    elif lookup["status"] == MULTIPLE_MATCHES:
        payload["results"] = LeadMatchSerializer(lookup["leads"], many=True).data
    return payload


# Statistics query

DEFAULT_RANGE_DAYS = 30
MAX_RANGE_DAYS = 366


class StatsQuerySerializer(serializers.Serializer):
    """
    date_from / date_to are inclusive local dates. Defaults: the last 30 days.
    Only date_to given: the 30 days ending then. Only date_from given: up to today.
    """

    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    group = serializers.ChoiceField(choices=[("day", "Day"), ("month", "Month")], default="day")

    def validate(self, attrs):
        span = timedelta(days=DEFAULT_RANGE_DAYS - 1)
        date_from, date_to = attrs.get("date_from"), attrs.get("date_to")
        if date_to is None:
            date_to = local_today()
        if date_from is None:
            date_from = date_to - span
        if date_from > date_to:
            raise serializers.ValidationError({"date_from": ["Must be on or before date_to."]})
        if (date_to - date_from).days + 1 > MAX_RANGE_DAYS:
            raise serializers.ValidationError({"date_from": [f"The range can be at most {MAX_RANGE_DAYS} days."]})
        attrs["date_from"], attrs["date_to"] = date_from, date_to
        return attrs
