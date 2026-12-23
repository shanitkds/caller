"""Serializers for customers."""

from rest_framework import serializers

from core.exceptions import InvalidPhoneError
from core.utils import PhoneField, normalize_phone_number
from core.views import StrictFieldsMixin
from leads.models import Lead, Pipeline


PIPELINE_NAME_MAX = 80


LEAD_FIELDS = [
    "id",
    "name",
    "phone",
    "normalized_phone",
    "address",
    "location",
    "pipeline",
    "pipeline_label",
    "pipeline_is_default",
    "created_at",
    "updated_at",
]


class LeadSerializer(serializers.ModelSerializer):
    """List view: light fields only."""

    pipeline_label = serializers.CharField(source="pipeline.name", read_only=True)
    pipeline_is_default = serializers.BooleanField(source="pipeline.is_default", read_only=True)

    class Meta:
        model = Lead
        fields = LEAD_FIELDS
        read_only_fields = fields


class LeadDetailSerializer(LeadSerializer):
    """Detail view: adds call summary fields annotated by the selector."""

    total_calls = serializers.IntegerField(read_only=True, default=0)
    last_call_at = serializers.DateTimeField(read_only=True, default=None)
    last_call_result = serializers.CharField(read_only=True, default=None)
    pending_follow_up_date = serializers.DateField(read_only=True, default=None)

    class Meta(LeadSerializer.Meta):
        fields = LEAD_FIELDS + ["total_calls", "last_call_at", "last_call_result", "pending_follow_up_date"]
        read_only_fields = fields


class LeadMatchSerializer(LeadDetailSerializer):
    """A lead as shown in the incoming-call popup."""

    class Meta(LeadDetailSerializer.Meta):
        fields = [
            "id",
            "name",
            "phone",
            "address",
            "location",
            "pipeline",
            "pipeline_label",
            "pipeline_is_default",
            "total_calls",
            "last_call_at",
            "last_call_result",
            "pending_follow_up_date",
        ]
        read_only_fields = fields


def _validate_raw_phone(value):
    try:
        normalize_phone_number(value)
    except InvalidPhoneError:
        raise serializers.ValidationError("Enter a valid phone number.")
    return value.strip()


class LeadCreateSerializer(StrictFieldsMixin, serializers.Serializer):
    name = serializers.CharField(max_length=150)
    phone = serializers.CharField(max_length=25)
    address = serializers.CharField(required=False, allow_blank=True, default="")
    location = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    pipeline = serializers.PrimaryKeyRelatedField(
        queryset=Pipeline.objects.all(), required=False, help_text="Pipeline id. Defaults to the default pipeline."
    )
    confirm_shared_phone = serializers.BooleanField(default=False)

    def validate_phone(self, value):
        return _validate_raw_phone(value)


class LeadUpdateSerializer(StrictFieldsMixin, serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False)
    phone = serializers.CharField(max_length=25, required=False)
    address = serializers.CharField(required=False, allow_blank=True)
    location = serializers.CharField(max_length=120, required=False, allow_blank=True)
    pipeline = serializers.PrimaryKeyRelatedField(queryset=Pipeline.objects.all(), required=False)
    updated_at = serializers.DateTimeField(
        help_text="The updated_at value you last read. Protects against overwriting someone else's change."
    )

    def validate_phone(self, value):
        return _validate_raw_phone(value)


class LeadListQuerySerializer(serializers.Serializer):
    search = serializers.CharField(required=False, allow_blank=True, max_length=100)
    phone = PhoneField(required=False)
    pipeline = serializers.IntegerField(required=False, min_value=1, help_text="Pipeline id.")
    location = serializers.CharField(required=False, allow_blank=True, max_length=120)


# Pipelines

class PipelineSerializer(serializers.ModelSerializer):
    """A pipeline with how many customers use it (annotated by the service)."""

    lead_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Pipeline
        fields = ["id", "name", "is_default", "lead_count", "created_at", "updated_at"]
        read_only_fields = fields


class PipelineWriteSerializer(StrictFieldsMixin, serializers.Serializer):
    """Create or rename a pipeline (Admin only). Names are unique, ignoring case."""

    name = serializers.CharField(max_length=PIPELINE_NAME_MAX)

    def validate_name(self, value):
        value = " ".join(value.split())
        if not value:
            raise serializers.ValidationError("This field may not be blank.")
        others = Pipeline.objects.filter(name__iexact=value)
        current = self.context.get("pipeline")
        if current is not None:
            others = others.exclude(pk=current.pk)
        if others.exists():
            raise serializers.ValidationError("A pipeline with this name already exists.")
        return value
