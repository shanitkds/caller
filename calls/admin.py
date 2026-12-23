from django.contrib import admin

from calls.models import CallHistory


@admin.register(CallHistory)
class CallHistoryAdmin(admin.ModelAdmin):
    list_display = [
        "unique_call_id",
        "phone_number",
        "lead",
        "staff",
        "call_status",
        "call_outcome",
        "call_result",
        "call_started_at",
        "duration",
    ]
    list_filter = ["call_status", "call_outcome", "call_result", "call_type", "follow_up_required"]
    search_fields = ["phone_number", "unique_call_id", "lead__name", "staff__name"]
    raw_id_fields = ["lead", "staff"]
    readonly_fields = ["unique_call_id", "created_at", "updated_at"]
    date_hierarchy = "call_started_at"
