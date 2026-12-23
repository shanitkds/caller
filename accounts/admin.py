from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from accounts.models import User


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    list_display = ["username", "name", "email", "phone", "role", "is_active", "created_at"]
    list_filter = ["role", "is_active"]
    search_fields = ["username", "name", "email", "phone"]
    ordering = ["-created_at"]
    readonly_fields = ["is_staff", "last_login", "date_joined", "created_at", "updated_at"]
    fieldsets = (
        (None, {"fields": ("username", "password")}),
        ("Profile", {"fields": ("name", "email", "phone")}),
        ("Access", {"fields": ("role", "is_active", "is_staff", "is_superuser")}),
        ("Dates", {"fields": ("last_login", "date_joined", "created_at", "updated_at")}),
    )
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("username", "name", "email", "role", "password1", "password2")}),
    )
