"""Shared helpers for API tests."""

import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.services import issue_tokens
from calls.models import CallHistory, CallOutcome, CallStatus
from core.utils import normalize_phone_number
from leads.models import Lead, Pipeline


User = get_user_model()

PASSWORD = "Str0ng-Pass!2026"
PHONE = "+919876543210"


def make_admin(username="admin", **extra):
    defaults = {"email": f"{username}@example.com", "name": username.title()}
    defaults.update(extra)
    return User.objects.create_superuser(username=username, password=PASSWORD, **defaults)


def make_staff(username="staff", **extra):
    defaults = {"email": f"{username}@example.com", "name": username.title()}
    defaults.update(extra)
    return User.objects.create_user(username=username, password=PASSWORD, **defaults)


class BaseAPITestCase(APITestCase):
    def setUp(self):
        super().setUp()
        cache.clear()  # reset throttle counters between tests

    def auth(self, user):
        """Send requests as `user` with a real JWT access token."""
        tokens = issue_tokens(user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        return tokens

    def logout_client(self):
        self.client.credentials()

    def assertError(self, response, status_code, code):
        self.assertEqual(response.status_code, status_code, response.content)
        self.assertEqual(response.json()["error"]["code"], code, response.content)


def pipeline(name):
    """One of the pipelines the migration creates (Webinar, Seminar, Meta Ads, College Admissions, Direct Call)."""
    return Pipeline.objects.get(name=name)


def make_lead(name="Mohammed", phone=PHONE, **extra):
    return Lead.objects.create(name=name, phone=phone, normalized_phone=normalize_phone_number(phone), **extra)


def make_call(staff, lead=None, phone=PHONE, started=None, **extra):
    started = started or timezone.now() - timedelta(minutes=10)
    defaults = {
        "unique_call_id": uuid.uuid4(),
        "phone_number": phone,
        "staff": staff,
        "lead": lead,
        "call_started_at": started,
        "call_status": CallStatus.COMPLETED,
        "call_outcome": CallOutcome.ANSWERED,
    }
    defaults.update(extra)
    return CallHistory.objects.create(**defaults)


class CallFlowMixin:
    """Drive the lifecycle endpoints like the mobile app would."""

    def start(self, phone=PHONE, call_id=None, started=None):
        call_id = call_id or uuid.uuid4()
        started = started or timezone.now() - timedelta(minutes=2)
        response = self.client.post(
            reverse("call-start"),
            {"unique_call_id": str(call_id), "phone_number": phone, "call_started_at": started.isoformat()},
            format="json",
        )
        return call_id, response

    def answer(self, call_id, at=None):
        at = at or timezone.now() - timedelta(minutes=1, seconds=30)
        return self.client.post(
            reverse("call-answer", args=[call_id]), {"call_answered_at": at.isoformat()}, format="json"
        )

    def end(self, call_id, outcome="ANSWERED", at=None, **extra):
        at = at or timezone.now() - timedelta(seconds=30)
        body = {"call_ended_at": at.isoformat(), "outcome": outcome, **extra}
        return self.client.post(reverse("call-end", args=[call_id]), body, format="json")

    def complete(self, call_id, **body):
        body.setdefault("call_result", "INTERESTED")
        return self.client.post(reverse("call-complete", args=[call_id]), body, format="json")
