"""Centralized roles and permissions: the single place where ADMIN and STAFF are checked."""

from django.db import models
from rest_framework.permissions import SAFE_METHODS, BasePermission


# Roles: the single place where ADMIN and STAFF are defined and checked.
#
# Views use the permission classes; services and other permissions use the
# helper functions. Nothing else compares roles directly.


class Role(models.TextChoices):
    ADMIN = "ADMIN", "Admin"
    STAFF = "STAFF", "Staff"


# Helper functions

def has_role(user, role):
    """True if the user is logged in, active and has the given role."""
    return bool(
        user is not None
        and user.is_authenticated
        and user.is_active
        and getattr(user, "role", None) == role
    )


def is_admin(user):
    return has_role(user, Role.ADMIN)


def is_staff(user):
    """True for the STAFF role. This does not read Django's `user.is_staff` flag."""
    return has_role(user, Role.STAFF)


def is_admin_or_staff(user):
    return is_admin(user) or is_staff(user)


# DRF permission classes

class IsAdmin(BasePermission):
    message = "Only admins can do this."

    def has_permission(self, request, view):
        return is_admin(request.user)


class IsStaff(BasePermission):
    message = "Only staff members can do this."

    def has_permission(self, request, view):
        return is_staff(request.user)


class IsAdminOrStaff(BasePermission):
    message = "You do not have access to this."

    def has_permission(self, request, view):
        return is_admin_or_staff(request.user)


class IsAdminOrReadOnly(BasePermission):
    """Admin and Staff may read; only Admin may create, change or delete (e.g. pipelines)."""

    message = "Only admins can do this."

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return is_admin_or_staff(request.user)
        return is_admin(request.user)


# Record-level access rules (which customer or call a user may see or change).


# Lead fields a STAFF user may change. Everything else is Admin-only, except
# `pipeline`, which staff may set only while it still has its default value.
STAFF_EDITABLE_LEAD_FIELDS = frozenset({"name", "address", "location", "other_details"})


# Helper functions

def can_access_lead(user, lead):
    """Every Admin and Staff user may view any customer (caller ID needs it)."""
    return is_admin_or_staff(user)


def can_access_call(user, call):
    """Admin sees every call; staff see only calls they handled."""
    if is_admin(user):
        return True
    return is_staff(user) and call.staff_id == user.id


def can_modify_call(user, call):
    """Only the person who handled a call may send its events and post-call form."""
    return is_admin_or_staff(user) and call.staff_id == user.id


def can_edit_lead_field(user, field, lead):
    """Field-level edit rule for customers."""
    if is_admin(user):
        return True
    if not is_staff(user):
        return False
    if field in STAFF_EDITABLE_LEAD_FIELDS:
        return True
    if field == "pipeline":
        return lead.pipeline.is_default
    return False


# DRF object-level permission classes

class CanAccessLead(BasePermission):
    message = "You do not have access to this customer."

    def has_object_permission(self, request, view, obj):
        return can_access_lead(request.user, obj)


class CanAccessCall(BasePermission):
    message = "You do not have access to this call."

    def has_object_permission(self, request, view, obj):
        return can_access_call(request.user, obj)


class IsCallOwner(BasePermission):
    message = "Only the staff member who handled this call can update it."

    def has_object_permission(self, request, view, obj):
        return can_modify_call(request.user, obj)
