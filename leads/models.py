"""The Pipeline and Lead (customer) models."""

from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower


DEFAULT_PIPELINE_NAME = "Direct Call"


class Pipeline(models.Model):
    """
    Where a customer came from (Webinar, Meta Ads, ...). Admin creates,
    renames and deletes pipelines. One primary pipeline per lead in the MVP.

    Exactly one pipeline is the default (Direct Call): new customers get it
    when no pipeline is chosen, and it can be renamed but never deleted.
    """

    name = models.CharField(max_length=80)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(Lower("name"), name="pipeline_name_ci_unique"),
            models.UniqueConstraint(fields=["is_default"], condition=Q(is_default=True), name="one_default_pipeline"),
        ]

    def __str__(self):
        return self.name


def default_pipeline_id():
    """The default pipeline's id (created if missing). Used as Lead.pipeline's default."""
    pipeline, _ = Pipeline.objects.get_or_create(is_default=True, defaults={"name": DEFAULT_PIPELINE_NAME})
    return pipeline.pk


class Lead(models.Model):
    """
    A customer. The phone number is NOT unique: family members may share one
    number, so lookups can return several leads.
    """

    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=25, help_text="As entered, for display.")
    normalized_phone = models.CharField(max_length=16, db_index=True, help_text="E.164, e.g. +919876543210.")
    address = models.TextField(blank=True)
    location = models.CharField(max_length=120, blank=True, db_index=True)
    # PROTECT: a pipeline that still has customers cannot be deleted.
    pipeline = models.ForeignKey(Pipeline, on_delete=models.PROTECT, related_name="leads", default=default_pipeline_id)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["-created_at"], name="lead_created_desc_idx")]

    def __str__(self):
        return f"{self.name} ({self.normalized_phone})"


class LeadOtherDetail(models.Model):
    """
    Extra key-value details for a customer (for example "Father Name": "Abdul Rahman").
    Stored in a separate table so the core Lead table stays lean and keys are
    unique per customer (ignoring case).
    """

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="other_details")
    key = models.CharField(max_length=80)
    value = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(Lower("key"), "lead", name="lead_other_detail_lead_key_ci_unique"),
        ]
        indexes = [
            models.Index(fields=["lead", "key"], name="lead_other_det_lead_key_idx"),
        ]

    def __str__(self):
        return f"{self.lead_id} - {self.key}: {self.value}"
