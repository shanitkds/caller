from django.contrib import admin

from leads.models import Lead, LeadOtherDetail, Pipeline


class LeadOtherDetailInline(admin.TabularInline):
    model = LeadOtherDetail
    extra = 0
    fields = ["key", "value", "created_at", "updated_at"]
    readonly_fields = ["created_at", "updated_at"]


@admin.register(Pipeline)
class PipelineAdmin(admin.ModelAdmin):
    list_display = ["name", "is_default", "created_at"]
    search_fields = ["name"]
    readonly_fields = ["is_default", "created_at", "updated_at"]


@admin.register(Lead)
class LeadAdmin(admin.ModelAdmin):
    list_display = ["name", "normalized_phone", "location", "pipeline", "created_at"]
    list_filter = ["pipeline"]
    list_select_related = ["pipeline"]
    search_fields = ["name", "normalized_phone", "phone", "location"]
    readonly_fields = ["created_at", "updated_at"]
    inlines = [LeadOtherDetailInline]
