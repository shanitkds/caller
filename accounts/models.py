"""The custom User model (ADMIN / STAFF roles)."""

from django.contrib.auth.models import AbstractUser, UserManager as DjangoUserManager
from django.db import models

from core.permissions import Role


class UserManager(DjangoUserManager):
    """create_user always makes STAFF; create_superuser makes ADMIN."""

    def create_user(self, username, email=None, password=None, **extra_fields):
        extra_fields["role"] = Role.STAFF
        extra_fields["is_superuser"] = False
        return self._create_user(username, email, password, **extra_fields)

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields["role"] = Role.ADMIN
        extra_fields["is_superuser"] = True
        return self._create_user(username, email, password, **extra_fields)


class User(AbstractUser):
    name = models.CharField(max_length=150)
    email = models.EmailField(unique=True)
    phone = models.CharField(max_length=16, blank=True)
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.STAFF, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = UserManager()

    REQUIRED_FIELDS = ["email", "name"]

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["role", "is_active"], name="user_role_active_idx")]

    def save(self, *args, **kwargs):
        # Only admins may open the Django admin site.
        self.is_staff = self.role == Role.ADMIN
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "role" in update_fields:
            kwargs["update_fields"] = set(update_fields) | {"is_staff"}
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name or self.username} ({self.role})"
