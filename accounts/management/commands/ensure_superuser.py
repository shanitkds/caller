"""Idempotent superuser creation for container startup.

Reads credentials from environment variables:
  - DJANGO_SUPERUSER_USERNAME
  - DJANGO_SUPERUSER_EMAIL
  - DJANGO_SUPERUSER_PASSWORD
  - DJANGO_SUPERUSER_NAME (optional; falls back to username)
  - DJANGO_SUPERUSER_PHONE (optional; defaults to empty string)

Uses accounts.User.objects.create_superuser() so role=ADMIN and is_staff=True
are set consistently. Never resets an existing user's password and never logs
credentials.
"""

import os

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError


User = get_user_model()


class Command(BaseCommand):
    help = "Create the configured superuser from environment variables if it does not already exist."

    def handle(self, *args, **options):
        username = os.environ.get("DJANGO_SUPERUSER_USERNAME", "").strip()
        email = os.environ.get("DJANGO_SUPERUSER_EMAIL", "").strip().lower()
        password = os.environ.get("DJANGO_SUPERUSER_PASSWORD", "")
        name = os.environ.get("DJANGO_SUPERUSER_NAME", "").strip() or username
        phone = os.environ.get("DJANGO_SUPERUSER_PHONE", "").strip()

        if not (username and email and password):
            self.stdout.write(
                "Superuser environment variables not fully configured; skipping automatic creation."
            )
            return

        if (
            User.objects.filter(username__iexact=username).exists()
            or User.objects.filter(email__iexact=email).exists()
        ):
            self.stdout.write("Configured superuser already exists; skipping creation.")
            return

        probe = User(username=username, email=email, name=name, phone=phone)
        try:
            validate_password(password, user=probe)
        except ValidationError as exc:
            raise CommandError("Configured superuser password failed validation: " + " ".join(exc.messages))

        User.objects.create_superuser(
            username=username,
            email=email,
            password=password,
            name=name,
            phone=phone,
        )
        self.stdout.write(self.style.SUCCESS("Configured superuser created successfully."))
