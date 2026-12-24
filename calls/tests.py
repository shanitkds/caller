"""Tests for caller lookup, the call lifecycle and statistics."""

import uuid
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from calls.models import CallHistory, CallOutcome, CallStatus
from core.testing import (
    PHONE,
    BaseAPITestCase,
    CallFlowMixin,
    make_admin,
    make_call,
    make_lead,
    make_staff,
    pipeline,
)
from leads.models import Lead, LeadOtherDetail


class CallerLookupTests(BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.staff = make_staff()
        self.auth(self.staff)

    def lookup(self, phone):
        return self.client.get(reverse("caller-lookup"), {"phone": phone})

    def test_new_user(self):
        response = self.lookup("9876543210")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "NEW_USER", "phone": PHONE})

    def test_existing_user(self):
        lead = make_lead(address="Malappuram", pipeline=pipeline("Webinar"))
        make_call(self.staff, lead, call_result="INTERESTED")
        body = self.lookup("+91 98765 43210").json()
        self.assertEqual(body["status"], "EXISTING_USER")
        customer = body["customer"]
        self.assertEqual(customer["id"], lead.id)
        self.assertEqual(customer["address"], "Malappuram")
        self.assertEqual(customer["pipeline"], pipeline("Webinar").id)
        self.assertEqual(customer["pipeline_label"], "Webinar")
        self.assertEqual(customer["total_calls"], 1)
        self.assertEqual(customer["last_call_result"], "INTERESTED")

    def test_multiple_matches_for_shared_family_number(self):
        make_lead("Mohammed")
        make_lead("Fathima")
        body = self.lookup(PHONE).json()
        self.assertEqual(body["status"], "MULTIPLE_MATCHES")
        self.assertEqual({r["name"] for r in body["results"]}, {"Mohammed", "Fathima"})

    def test_invalid_phone(self):
        self.assertError(self.lookup("12"), 400, "VALIDATION_ERROR")

    def test_lookup_runs_one_lead_query(self):
        make_lead("Mohammed")
        make_lead("Fathima")
        # One query for the leads (summary fields are subqueries) plus one for the auth user.
        with self.assertNumQueries(2):
            self.lookup(PHONE)

    def test_requires_login(self):
        self.logout_client()
        self.assertError(self.lookup(PHONE), 401, "NOT_AUTHENTICATED")


TOMORROW = (timezone.localdate() + timedelta(days=1)).isoformat()


class CallLifecycleTests(CallFlowMixin, BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.staff = make_staff()
        self.auth(self.staff)

    def test_full_flow_for_new_customer(self):
        call_id, response = self.start()
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["lookup"]["status"], "NEW_USER")
        self.assertEqual(response.json()["call"]["call_status"], "RINGING")

        self.assertEqual(self.answer(call_id).json()["call_status"], "ANSWERED")
        ended = self.end(call_id).json()
        self.assertEqual(ended["call_status"], "FORM_PENDING")
        self.assertEqual(ended["call_outcome"], "ANSWERED")
        self.assertGreaterEqual(ended["duration"], 59)

        response = self.complete(
            call_id,
            new_lead={"name": "Mohammed", "location": "Malappuram", "pipeline": pipeline("Webinar").id},
            notes="Interested in admission",
            call_result="FOLLOW_UP_REQUIRED",
            follow_up_date=TOMORROW,
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["call_status"], "COMPLETED")
        self.assertTrue(body["follow_up_required"])
        lead = Lead.objects.get()
        self.assertEqual(lead.normalized_phone, PHONE)
        self.assertEqual(body["lead"]["id"], lead.id)

        # The same customer calls again: recognised, and a new separate record.
        call_id_2, response = self.start()
        self.assertEqual(response.json()["lookup"]["status"], "EXISTING_USER")
        self.assertEqual(response.json()["call"]["lead"]["id"], lead.id)
        self.assertEqual(CallHistory.objects.count(), 2)
        self.assertNotEqual(call_id, call_id_2)

    def test_same_customer_three_calls_gives_three_records_one_lead(self):
        lead = make_lead()
        for _ in range(3):
            call_id, _ = self.start()
            self.end(call_id)
            self.assertEqual(self.complete(call_id, lead_id=lead.id).status_code, 200)
        self.assertEqual(CallHistory.objects.filter(lead=lead).count(), 3)
        self.assertEqual(Lead.objects.count(), 1)

    def test_missed_and_rejected_calls(self):
        call_id, _ = self.start()
        ended = self.end(call_id, outcome="MISSED").json()
        self.assertEqual(ended["call_outcome"], "MISSED")
        self.assertEqual(ended["call_status"], "FORM_PENDING")
        self.assertEqual(ended["duration"], 0)

        call_id, _ = self.start()
        ended = self.end(call_id, outcome="REJECTED", form_required=False).json()
        self.assertEqual(ended["call_status"], "REJECTED")
        # A missed/rejected call can still get a post-call form later.
        lead = make_lead()
        self.assertEqual(self.complete(call_id, lead_id=lead.id, call_result="NO_RESPONSE").status_code, 200)

    def test_device_duration_wins(self):
        call_id, _ = self.start()
        self.answer(call_id)
        self.assertEqual(self.end(call_id, duration=42).json()["duration"], 42)

    def test_retried_events_do_not_duplicate(self):
        call_id, first = self.start()
        _, again = self.start(call_id=call_id)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(CallHistory.objects.count(), 1)

        self.answer(call_id)
        self.answer(call_id)
        self.end(call_id)
        self.assertEqual(self.end(call_id).status_code, 200)

        body = {"new_lead": {"name": "Mohammed"}}
        self.assertEqual(self.complete(call_id, **body).status_code, 200)
        self.assertEqual(self.complete(call_id, **body).status_code, 200)
        self.assertEqual(Lead.objects.count(), 1)

    def test_invalid_transitions(self):
        call_id, _ = self.start()
        self.answer(call_id)
        self.assertError(self.end(call_id, outcome="MISSED"), 409, "INVALID_CALL_TRANSITION")

    def test_complete_during_ringing_then_answer_and_end(self):
        call_id, _ = self.start()
        response = self.complete(call_id, new_lead={"name": "Mohammed"}, notes="Called during ring")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["call_status"], "COMPLETED")
        self.assertIsNone(body["call_ended_at"])
        self.assertIsNone(body["call_outcome"])

        answered = self.answer(call_id).json()
        self.assertEqual(answered["call_status"], "COMPLETED")
        self.assertIsNotNone(answered["call_answered_at"])

        ended = self.end(call_id, outcome="ANSWERED", duration=42).json()
        self.assertEqual(ended["call_status"], "COMPLETED")
        self.assertEqual(ended["call_outcome"], "ANSWERED")
        self.assertEqual(ended["duration"], 42)
        self.assertIsNotNone(ended["call_ended_at"])

        # Retried end does not overwrite the recorded duration.
        retried = self.end(call_id, outcome="ANSWERED", duration=99).json()
        self.assertEqual(retried["duration"], 42)

    def test_complete_during_ringing_then_missed(self):
        call_id, _ = self.start()
        self.assertEqual(self.complete(call_id, new_lead={"name": "Mohammed"}).status_code, 200)
        ended = self.end(call_id, outcome="MISSED").json()
        self.assertEqual(ended["call_status"], "COMPLETED")
        self.assertEqual(ended["call_outcome"], "MISSED")
        self.assertEqual(ended["duration"], 0)

    def test_complete_during_answered_then_end(self):
        call_id, _ = self.start()
        self.answer(call_id)
        response = self.complete(call_id, new_lead={"name": "Fathima"}, notes="Spoke live")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["call_status"], "COMPLETED")

        self.assertError(self.end(call_id, outcome="MISSED"), 409, "INVALID_CALL_TRANSITION")
        ended = self.end(call_id, outcome="ANSWERED", duration=75).json()
        self.assertEqual(ended["call_status"], "COMPLETED")
        self.assertEqual(ended["call_outcome"], "ANSWERED")
        self.assertEqual(ended["duration"], 75)

    def test_complete_validation(self):
        call_id, _ = self.start()
        self.end(call_id)
        self.assertError(self.complete(call_id), 400, "VALIDATION_ERROR")  # no lead
        lead = make_lead()
        both = self.complete(call_id, lead_id=lead.id, new_lead={"name": "X"})
        self.assertError(both, 400, "VALIDATION_ERROR")
        no_date = self.complete(call_id, lead_id=lead.id, follow_up_required=True)
        self.assertError(no_date, 400, "VALIDATION_ERROR")
        self.assertError(self.complete(call_id, lead_id=999999), 400, "VALIDATION_ERROR")

    def test_existing_customer_details_saved_with_the_call(self):
        lead = make_lead("Mohammed")
        call_id, _ = self.start()
        self.end(call_id)
        update = {"address": "Main Road", "location": "Tirur", "updated_at": lead.updated_at.isoformat()}
        response = self.complete(call_id, lead_id=lead.id, lead_update=update, notes="Asked about fees")
        self.assertEqual(response.status_code, 200, response.content)
        lead.refresh_from_db()
        self.assertEqual((lead.address, lead.location), ("Main Road", "Tirur"))
        self.assertEqual(response.json()["lead"]["location"], "Tirur")

    def test_customer_update_rules_roll_back_the_whole_form(self):
        lead = make_lead("Mohammed", pipeline=pipeline("Webinar"))
        call_id, _ = self.start()
        self.end(call_id)
        stale = {"location": "Tirur", "updated_at": "2000-01-01T00:00:00Z"}
        self.assertError(self.complete(call_id, lead_id=lead.id, lead_update=stale), 409, "LEAD_MODIFIED")
        # Staff can't move a customer off a non-default pipeline.
        blocked = {"pipeline": pipeline("Seminar").id, "updated_at": lead.updated_at.isoformat()}
        self.assertError(self.complete(call_id, lead_id=lead.id, lead_update=blocked), 403, "PERMISSION_DENIED")
        # The phone is not changed from this form.
        phone = {"phone": "9000000001", "updated_at": lead.updated_at.isoformat()}
        self.assertError(self.complete(call_id, lead_id=lead.id, lead_update=phone), 400, "VALIDATION_ERROR")
        # lead_update needs a known customer.
        new = self.complete(call_id, new_lead={"name": "X"}, lead_update={"updated_at": lead.updated_at.isoformat()})
        self.assertError(new, 400, "VALIDATION_ERROR")
        self.assertEqual(CallHistory.objects.get().call_status, "FORM_PENDING")
        lead.refresh_from_db()
        self.assertEqual(lead.location, "")

    def test_other_details_saved_with_new_lead_and_lead_update(self):
        # New caller with other_details.
        call_id, _ = self.start(phone="+919000000050")
        self.end(call_id)
        res = self.complete(
            call_id,
            new_lead={
                "name": "Salman",
                "other_details": [{"key": "Father Name", "value": "Kareem"}],
            },
        )
        self.assertEqual(res.status_code, 200, res.content)
        lead = Lead.objects.get(normalized_phone="+919000000050")
        self.assertEqual(
            list(lead.other_details.values_list("key", "value")),
            [("Father Name", "Kareem")],
        )

        # Known customer updated with other_details.
        call_id2, _ = self.start(phone="+919000000050")
        self.end(call_id2)
        res2 = self.complete(
            call_id2,
            lead_id=lead.id,
            lead_update={
                "updated_at": lead.updated_at.isoformat(),
                "other_details": [
                    {"key": "Father Name", "value": "Kareem K"},
                    {"key": "Mother Name", "value": "Amina"},
                ],
            },
        )
        self.assertEqual(res2.status_code, 200, res2.content)
        self.assertEqual(
            list(lead.other_details.values_list("key", "value")),
            [("Father Name", "Kareem K"), ("Mother Name", "Amina")],
        )

        # Duplicate key in lead_update rolls back the call form.
        call_id3, _ = self.start(phone="+919000000050")
        self.end(call_id3)
        lead.refresh_from_db()
        bad = self.complete(
            call_id3,
            lead_id=lead.id,
            lead_update={
                "updated_at": lead.updated_at.isoformat(),
                "other_details": [
                    {"key": "X", "value": "1"},
                    {"key": "x", "value": "2"},
                ],
            },
        )
        self.assertError(bad, 400, "VALIDATION_ERROR")
        self.assertEqual(CallHistory.objects.get(unique_call_id=call_id3).call_status, "FORM_PENDING")

    def test_shared_phone_conflict_rolls_back(self):
        make_lead("Mohammed")
        call_id, response = self.start()
        self.assertEqual(response.json()["lookup"]["status"], "EXISTING_USER")
        self.end(call_id)
        response = self.complete(call_id, new_lead={"name": "Fathima"})
        self.assertError(response, 409, "PHONE_ALREADY_EXISTS")
        self.assertEqual(CallHistory.objects.get().call_status, "FORM_PENDING")
        response = self.complete(call_id, new_lead={"name": "Fathima", "confirm_shared_phone": True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Lead.objects.count(), 2)

    def test_hidden_number(self):
        call_id = uuid.uuid4()
        response = self.client.post(
            reverse("call-start"),
            {"unique_call_id": str(call_id), "phone_number": None, "call_started_at": timezone.now().isoformat()},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["lookup"], {"status": "NEW_USER", "phone": None})
        self.end(call_id, at=timezone.now())
        # The form must supply the number.
        self.assertError(self.complete(call_id, new_lead={"name": "X"}), 400, "INVALID_PHONE")
        ok = self.complete(call_id, new_lead={"name": "X", "phone": "9123456789"})
        self.assertEqual(ok.json()["phone_number"], "+919123456789")

    def test_future_timestamp_rejected(self):
        _, response = self.start(started=timezone.now() + timedelta(hours=1))
        self.assertError(response, 400, "VALIDATION_ERROR")


class CallAccessTests(CallFlowMixin, BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.staff = make_staff()
        self.other = make_staff("other")
        self.lead = make_lead()
        self.my_call = make_call(self.staff, self.lead)
        self.other_call = make_call(self.other, self.lead)

    def test_staff_sees_only_own_calls(self):
        self.auth(self.staff)
        response = self.client.get(reverse("call-list"))
        self.assertEqual([c["id"] for c in response.json()["results"]], [self.my_call.id])
        # The staff filter is ignored for staff.
        response = self.client.get(reverse("call-list"), {"staff": self.other.id})
        self.assertEqual(response.json()["count"], 1)
        detail = self.client.get(reverse("call-detail", args=[self.other_call.unique_call_id]))
        self.assertError(detail, 404, "NOT_FOUND")

    def test_staff_cannot_touch_another_staff_call(self):
        self.auth(self.staff)
        response = self.end(self.other_call.unique_call_id)
        self.assertError(response, 404, "NOT_FOUND")

    def test_start_with_someone_elses_call_id(self):
        self.auth(self.staff)
        _, response = self.start(call_id=self.other_call.unique_call_id)
        self.assertError(response, 404, "NOT_FOUND")

    def test_admin_sees_all_and_filters_by_staff(self):
        self.auth(self.admin)
        self.assertEqual(self.client.get(reverse("call-list")).json()["count"], 2)
        response = self.client.get(reverse("call-list"), {"staff": self.other.id})
        self.assertEqual([c["id"] for c in response.json()["results"]], [self.other_call.id])
        detail = self.client.get(reverse("call-detail", args=[self.other_call.unique_call_id]))
        self.assertEqual(detail.status_code, 200)

    def test_admin_cannot_change_a_staff_members_call(self):
        self.auth(self.admin)
        response = self.end(self.other_call.unique_call_id)
        self.assertError(response, 403, "PERMISSION_DENIED")


class CallListFilterTests(CallFlowMixin, BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.staff = make_staff()
        self.auth(self.staff)

    def test_pending_forms(self):
        call_id, _ = self.start()
        self.end(call_id)
        response = self.client.get(reverse("call-list"), {"status": "FORM_PENDING"})
        self.assertEqual([c["unique_call_id"] for c in response.json()["results"]], [str(call_id)])

    def test_follow_up_filters(self):
        today = timezone.localdate()
        lead_a = make_lead("A")
        lead_b = make_lead("B", phone="+919000000001")
        now = timezone.now()
        # Lead A: an old follow-up replaced by a newer completed call without one.
        make_call(self.staff, lead_a, started=now - timedelta(days=3),
                  follow_up_required=True, follow_up_date=today - timedelta(days=1))
        make_call(self.staff, lead_a, started=now - timedelta(days=1))
        # Lead B: an overdue follow-up still open.
        overdue = make_call(self.staff, lead_b, started=now - timedelta(days=5),
                            follow_up_required=True, follow_up_date=today - timedelta(days=2))

        def ids(value):
            return [c["id"] for c in self.client.get(reverse("call-list"), {"follow_up": value}).json()["results"]]

        self.assertEqual(ids("pending"), [overdue.id])
        self.assertEqual(ids("overdue"), [overdue.id])
        self.assertEqual(ids("upcoming"), [])

    def test_date_filter(self):
        make_call(self.staff, started=timezone.now() - timedelta(days=10))
        recent = make_call(self.staff)
        today = timezone.localdate().isoformat()
        response = self.client.get(reverse("call-list"), {"date_from": today, "date_to": today})
        self.assertEqual([c["id"] for c in response.json()["results"]], [recent.id])

    def test_per_number_shows_each_number_once(self):
        now = timezone.now()
        make_call(self.staff, phone="+919000000001", started=now - timedelta(hours=3))
        newest_a = make_call(self.staff, phone="+919000000001", started=now - timedelta(hours=1))
        b = make_call(self.staff, phone="+919000000002", started=now - timedelta(hours=2))
        hidden_1 = make_call(self.staff, phone=None, started=now - timedelta(hours=4))
        hidden_2 = make_call(self.staff, phone=None, started=now - timedelta(hours=5))

        body = self.client.get(reverse("call-list"), {"per_number": "true"}).json()
        rows = [(c["id"], c["number_call_count"]) for c in body["results"]]
        self.assertEqual(rows, [(newest_a.id, 2), (b.id, 1), (hidden_1.id, 1), (hidden_2.id, 1)])
        self.assertEqual(body["count"], 4)
        # Without the flag every call is listed.
        self.assertEqual(self.client.get(reverse("call-list")).json()["count"], 5)

    def test_per_number_counts_only_filtered_calls(self):
        now = timezone.now()
        make_call(self.staff, phone="+919000000001", started=now - timedelta(hours=2),
                  call_outcome=CallOutcome.MISSED, call_status=CallStatus.MISSED)
        answered = make_call(self.staff, phone="+919000000001", started=now - timedelta(hours=3))
        make_call(make_staff("other"), phone="+919000000001", started=now - timedelta(hours=1))

        body = self.client.get(reverse("call-list"), {"per_number": "true", "outcome": "ANSWERED"}).json()
        self.assertEqual([(c["id"], c["number_call_count"]) for c in body["results"]], [(answered.id, 1)])

    def test_per_number_with_follow_ups(self):
        today = timezone.localdate()
        lead = make_lead("A")
        due = make_call(self.staff, lead, follow_up_required=True, follow_up_date=today)
        body = self.client.get(reverse("call-list"), {"per_number": "true", "follow_up": "today"}).json()
        self.assertEqual([(c["id"], c["number_call_count"]) for c in body["results"]], [(due.id, 1)])


class StatsTests(BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.staff = make_staff()
        self.other = make_staff("other")
        make_staff("idle")
        lead = make_lead(pipeline=pipeline("Webinar"))
        make_lead("B", phone="+919000000001", pipeline=pipeline("Webinar"))
        make_lead("C", phone="+919000000002", pipeline=pipeline("Meta Ads"))

        make_call(self.staff, lead, duration=60)
        make_call(self.staff, lead, duration=120)
        make_call(self.staff, call_outcome=CallOutcome.MISSED, call_status=CallStatus.FORM_PENDING)
        make_call(self.other, call_outcome=CallOutcome.REJECTED, call_status=CallStatus.REJECTED)
        # Outside the default 30-day range.
        make_call(self.staff, started=timezone.now() - timedelta(days=60))

    def test_admin_totals(self):
        self.auth(self.admin)
        body = self.client.get(reverse("stats-calls")).json()
        self.assertEqual(body["total"], 4)
        self.assertEqual(body["answered"], 2)
        self.assertEqual(body["missed"], 1)
        self.assertEqual(body["rejected"], 1)
        self.assertEqual(body["pending_forms"], 1)
        self.assertEqual(body["completed_forms"], 2)
        self.assertEqual(body["avg_duration"], 90.0)

    def test_staff_sees_only_own_totals(self):
        self.auth(self.staff)
        body = self.client.get(reverse("stats-calls")).json()
        self.assertEqual(body["total"], 3)
        self.assertEqual(body["rejected"], 0)

    def test_staff_breakdown_includes_idle_staff(self):
        self.auth(self.admin)
        rows = {r["username"]: r for r in self.client.get(reverse("stats-staff")).json()["results"]}
        self.assertEqual(rows["staff"]["total"], 3)
        self.assertEqual(rows["staff"]["missed"], 1)
        self.assertEqual(rows["other"]["rejected"], 1)
        self.assertEqual(rows["idle"]["total"], 0)
        self.assertNotIn("admin", rows)

    def test_pipeline_counts(self):
        self.auth(self.admin)
        results = self.client.get(reverse("stats-pipelines")).json()["results"]
        rows = {r["label"]: r["lead_count"] for r in results}
        self.assertEqual(rows["Webinar"], 2)
        self.assertEqual(rows["Meta Ads"], 1)
        self.assertEqual(rows["Seminar"], 0)
        self.assertEqual(results[0]["pipeline"], pipeline("Webinar").id)  # largest first

    def test_timeline(self):
        self.auth(self.admin)
        body = self.client.get(reverse("stats-timeline"), {"group": "day"}).json()
        self.assertEqual(sum(r["total"] for r in body["results"]), 4)
        monthly = self.client.get(
            reverse("stats-timeline"),
            {"group": "month", "date_from": (timezone.localdate() - timedelta(days=90)).isoformat()},
        ).json()
        self.assertEqual(sum(r["total"] for r in monthly["results"]), 5)
        self.assertEqual(len(monthly["results"][0]["period"]), 7)  # "YYYY-MM"

    def test_admin_only_endpoints(self):
        self.auth(self.staff)
        self.assertError(self.client.get(reverse("stats-staff")), 403, "PERMISSION_DENIED")
        self.assertError(self.client.get(reverse("stats-pipelines")), 403, "PERMISSION_DENIED")

    def test_bad_range(self):
        self.auth(self.admin)
        response = self.client.get(reverse("stats-calls"), {"date_from": "2026-12-10", "date_to": "2026-12-01"})
        self.assertError(response, 400, "VALIDATION_ERROR")


# Caller details: the WebSocket (ws/calls/) and its HTTP fallback.

from unittest import mock  # noqa: E402

from asgiref.sync import sync_to_async  # noqa: E402
from channels.testing import WebsocketCommunicator  # noqa: E402
from django.test import TransactionTestCase, override_settings  # noqa: E402
from rest_framework_simplejwt.tokens import AccessToken  # noqa: E402

from accounts.services import issue_tokens  # noqa: E402
from config.asgi import application  # noqa: E402


IN_MEMORY_LAYER = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


class CallerDetailsHTTPTests(CallFlowMixin, BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.staff = make_staff()
        self.auth(self.staff)

    def details(self, call_id):
        return self.client.get(reverse("call-caller-details", args=[call_id]))

    def test_existing_customer_has_full_details(self):
        lead = make_lead(address="Malappuram", location="Kochi", pipeline=pipeline("Webinar"))
        LeadOtherDetail.objects.create(lead=lead, key="Father Name", value="Abdul Rahman")
        make_call(self.staff, lead, call_result="INTERESTED")
        call_id, _ = self.start()
        body = self.details(call_id).json()
        self.assertEqual(body["type"], "caller_details")
        self.assertEqual(body["call_id"], str(call_id))
        self.assertEqual(body["status"], "EXISTING_USER")
        customer = body["customer"]
        self.assertEqual(customer["id"], lead.id)
        self.assertEqual(customer["address"], "Malappuram")
        self.assertEqual(customer["pipeline_label"], "Webinar")
        self.assertEqual(
            [(d["key"], d["value"]) for d in customer["other_details"]],
            [("Father Name", "Abdul Rahman")],
        )
        self.assertIn("created_at", customer)
        self.assertEqual(customer["total_calls"], 2)  # the earlier call and this one
        self.assertEqual(customer["last_call_result"], "INTERESTED")

    def test_several_customers_and_new_caller(self):
        make_lead("Mohammed")
        make_lead("Fathima")
        call_id, _ = self.start()
        body = self.details(call_id).json()
        self.assertEqual(body["status"], "MULTIPLE_MATCHES")
        self.assertEqual({r["name"] for r in body["results"]}, {"Mohammed", "Fathima"})

        call_id, _ = self.start(phone="+919000000001")
        self.assertEqual(self.details(call_id).json()["status"], "NEW_USER")

    def test_hidden_number(self):
        call_id, _ = self.start(phone=None)
        self.assertEqual(self.details(call_id).json(), {
            "type": "caller_details", "call_id": str(call_id), "status": "NEW_USER", "phone": None,
        })

    def test_another_staff_members_call_is_not_found(self):
        call_id, _ = self.start()
        self.auth(make_staff("other"))
        self.assertError(self.details(call_id), 404, "NOT_FOUND")

    def test_admin_can_read_any_call(self):
        call_id, _ = self.start()
        self.auth(make_admin())
        self.assertEqual(self.details(call_id).status_code, 200)

    def test_requires_login(self):
        call_id, _ = self.start()
        self.logout_client()
        self.assertError(self.details(call_id), 401, "NOT_AUTHENTICATED")

    def test_a_failed_push_does_not_fail_the_answer(self):
        call_id, _ = self.start()
        with mock.patch("calls.realtime.get_channel_layer", side_effect=RuntimeError("redis down")):
            with self.assertLogs("calls.realtime", level="ERROR"), self.captureOnCommitCallbacks(execute=True):
                response = self.answer(call_id)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["call_status"], "ANSWERED")


@override_settings(CHANNEL_LAYERS=IN_MEMORY_LAYER)
class CallSocketTests(TransactionTestCase):
    """The phone's WebSocket, through the real ASGI application."""

    def setUp(self):
        self.staff = make_staff()
        self.lead = make_lead(location="Kochi")
        self.call = make_call(self.staff, self.lead, call_status=CallStatus.RINGING, call_outcome=None)

    async def connect(self):
        socket = WebsocketCommunicator(application, "/ws/calls/")
        connected, _ = await socket.connect()
        self.assertTrue(connected)
        return socket

    async def authed(self, user=None):
        tokens = await sync_to_async(issue_tokens)(user or self.staff)
        socket = await self.connect()
        await socket.send_json_to({"type": "auth", "token": tokens["access"]})
        self.assertEqual(await socket.receive_json_from(), {"type": "auth_ok"})
        return socket

    async def assertClosedUnauthorized(self, socket):
        output = await socket.receive_output()
        self.assertEqual(output["type"], "websocket.close")
        self.assertEqual(output["code"], 4401)

    async def test_bad_token_closes(self):
        socket = await self.connect()
        await socket.send_json_to({"type": "auth", "token": "not-a-token"})
        await self.assertClosedUnauthorized(socket)

    async def test_request_before_auth_closes(self):
        socket = await self.connect()
        await socket.send_json_to({"type": "caller_details", "call_id": str(self.call.unique_call_id)})
        await self.assertClosedUnauthorized(socket)

    async def test_expired_token_closes(self):
        token = await sync_to_async(AccessToken.for_user)(self.staff)
        token.set_exp(lifetime=-timedelta(seconds=1))
        socket = await self.connect()
        await socket.send_json_to({"type": "auth", "token": str(token)})
        await self.assertClosedUnauthorized(socket)

    async def test_disabled_account_closes(self):
        tokens = await sync_to_async(issue_tokens)(self.staff)
        self.staff.is_active = False
        await sync_to_async(self.staff.save)()
        socket = await self.connect()
        await socket.send_json_to({"type": "auth", "token": tokens["access"]})
        await self.assertClosedUnauthorized(socket)

    async def test_no_auth_in_time_closes(self):
        with mock.patch("calls.consumers.AUTH_TIMEOUT", 0.05):
            socket = await self.connect()
            await self.assertClosedUnauthorized(socket)

    async def test_ping(self):
        socket = await self.authed()
        await socket.send_json_to({"type": "ping"})
        self.assertEqual(await socket.receive_json_from(), {"type": "pong"})
        await socket.disconnect()

    async def test_details_on_request(self):
        socket = await self.authed()
        await socket.send_json_to({"type": "caller_details", "call_id": str(self.call.unique_call_id)})
        body = await socket.receive_json_from()
        self.assertEqual(body["type"], "caller_details")
        self.assertEqual(body["status"], "EXISTING_USER")
        self.assertEqual(body["customer"]["location"], "Kochi")
        await socket.disconnect()

    async def test_another_staff_members_call_is_not_found(self):
        other = await sync_to_async(make_staff)("other")
        socket = await self.authed(other)
        await socket.send_json_to({"type": "caller_details", "call_id": str(self.call.unique_call_id)})
        body = await socket.receive_json_from()
        self.assertEqual(body["type"], "error")
        self.assertEqual(body["code"], "NOT_FOUND")
        await socket.disconnect()

    async def test_answering_pushes_the_details_to_the_owner_only(self):
        mine = await self.authed()
        other = await self.authed(await sync_to_async(make_staff)("other"))

        def answer():
            from rest_framework.test import APIClient

            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_tokens(self.staff)['access']}")
            at = (timezone.now() - timedelta(minutes=5)).isoformat()
            return client.post(
                reverse("call-answer", args=[self.call.unique_call_id]), {"call_answered_at": at}, format="json"
            )

        response = await sync_to_async(answer)()
        self.assertEqual(response.status_code, 200, response.content)
        pushed = await mine.receive_json_from(timeout=2)
        self.assertEqual(pushed["type"], "caller_details")
        self.assertEqual(pushed["call_id"], str(self.call.unique_call_id))
        self.assertEqual(pushed["customer"]["id"], self.lead.id)
        self.assertTrue(await other.receive_nothing(timeout=0.2))
        await mine.disconnect()
        await other.disconnect()
