"""
Replace the fixed `pipeline` choice field on Lead with an Admin-managed
Pipeline table. The five old choices become rows, and every lead keeps its
pipeline.
"""

import django.db.models.deletion
import django.db.models.functions.text
from django.db import migrations, models

import leads.models


# The old TextChoices values and their labels.
OLD_CHOICES = [
    ("WEBINAR", "Webinar"),
    ("SEMINAR", "Seminar"),
    ("META_ADS", "Meta Ads"),
    ("COLLEGE_ADMISSIONS", "College Admissions"),
    ("DIRECT_CALL", "Direct Call"),
]
DEFAULT_CODE = "DIRECT_CALL"


def seed_pipelines(apps, schema_editor):
    Pipeline = apps.get_model("leads", "Pipeline")
    for code, name in OLD_CHOICES:
        Pipeline.objects.get_or_create(name=name, defaults={"is_default": code == DEFAULT_CODE})


def copy_codes_to_rows(apps, schema_editor):
    Pipeline = apps.get_model("leads", "Pipeline")
    Lead = apps.get_model("leads", "Lead")
    default = Pipeline.objects.get(is_default=True)
    for code, name in OLD_CHOICES:
        Lead.objects.filter(pipeline=code).update(pipeline_ref=Pipeline.objects.get(name=name))
    Lead.objects.filter(pipeline_ref__isnull=True).update(pipeline_ref=default)


def copy_rows_to_codes(apps, schema_editor):
    """Reverse: pipelines without an old code fall back to Direct Call."""
    Lead = apps.get_model("leads", "Lead")
    codes = {name: code for code, name in OLD_CHOICES}
    for lead in Lead.objects.select_related("pipeline_ref"):
        lead.pipeline = codes.get(lead.pipeline_ref.name, DEFAULT_CODE)
        lead.save(update_fields=["pipeline"])


class Migration(migrations.Migration):

    dependencies = [
        ("leads", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="Pipeline",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=80)),
                ("is_default", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "ordering": ["name"],
                "constraints": [
                    models.UniqueConstraint(
                        django.db.models.functions.text.Lower("name"), name="pipeline_name_ci_unique"
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("is_default", True)), fields=("is_default",), name="one_default_pipeline"
                    ),
                ],
            },
        ),
        migrations.RunPython(seed_pipelines, migrations.RunPython.noop),
        migrations.AddField(
            model_name="lead",
            name="pipeline_ref",
            field=models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to="leads.pipeline"
            ),
        ),
        migrations.RunPython(copy_codes_to_rows, copy_rows_to_codes),
        migrations.RemoveField(model_name="lead", name="pipeline"),
        migrations.RenameField(model_name="lead", old_name="pipeline_ref", new_name="pipeline"),
        migrations.AlterField(
            model_name="lead",
            name="pipeline",
            field=models.ForeignKey(
                default=leads.models.default_pipeline_id,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="leads",
                to="leads.pipeline",
            ),
        ),
    ]
