"""Tests for customer endpoints."""

from django.urls import reverse

from core.testing import PHONE, BaseAPITestCase, make_admin, make_call, make_lead, make_staff, pipeline
from leads.models import Lead, LeadOtherDetail, Pipeline


class LeadApiTests(BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.staff = make_staff()
        self.auth(self.staff)

    def test_create_lead_normalizes_phone(self):
        response = self.client.post(
            reverse("lead-list"),
            {"name": "Mohammed", "phone": "98765 43210", "location": "Malappuram", "pipeline": pipeline("Webinar").id},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(body["normalized_phone"], PHONE)
        self.assertEqual(body["pipeline_label"], "Webinar")
        self.assertEqual(body["total_calls"], 0)

    def test_invalid_phone(self):
        response = self.client.post(reverse("lead-list"), {"name": "X", "phone": "123"}, format="json")
        self.assertError(response, 400, "VALIDATION_ERROR")

    def test_shared_phone_needs_confirmation(self):
        make_lead("Mohammed")
        body = {"name": "Fathima", "phone": "+91 98765 43210"}
        response = self.client.post(reverse("lead-list"), body, format="json")
        self.assertError(response, 409, "PHONE_ALREADY_EXISTS")
        self.assertEqual(response.json()["error"]["details"]["matches"][0]["name"], "Mohammed")

        response = self.client.post(reverse("lead-list"), {**body, "confirm_shared_phone": True}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Lead.objects.filter(normalized_phone=PHONE).count(), 2)

    def test_list_search_and_filters(self):
        make_lead("Mohammed", location="Malappuram", pipeline=pipeline("Webinar"))
        make_lead("Arjun", phone="+919000000001", location="Kochi", pipeline=pipeline("Seminar"))

        def names(**params):
            return [lead["name"] for lead in self.client.get(reverse("lead-list"), params).json()["results"]]

        self.assertEqual(names(search="moham"), ["Mohammed"])
        self.assertEqual(names(search="00000001"), ["Arjun"])
        self.assertEqual(names(phone="9876543210"), ["Mohammed"])
        self.assertEqual(names(pipeline=pipeline("Seminar").id), ["Arjun"])
        self.assertEqual(names(location="koch"), ["Arjun"])

    def test_detail_includes_call_summary(self):
        lead = make_lead()
        make_call(self.staff, lead, call_result="INTERESTED", follow_up_required=True, follow_up_date="2030-01-01")
        body = self.client.get(reverse("lead-detail", args=[lead.id])).json()
        self.assertEqual(body["total_calls"], 1)
        self.assertEqual(body["last_call_result"], "INTERESTED")
        self.assertEqual(body["pending_follow_up_date"], "2030-01-01")

    def test_staff_sees_all_calls_of_a_customer(self):
        lead = make_lead()
        other = make_staff("other")
        make_call(self.staff, lead)
        make_call(other, lead)
        response = self.client.get(reverse("lead-calls", args=[lead.id]))
        self.assertEqual(response.json()["count"], 2)


class LeadUpdateTests(BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.staff = make_staff()
        self.lead = make_lead(location="Malappuram")

    def patch(self, **body):
        self.lead.refresh_from_db()
        body.setdefault("updated_at", self.lead.updated_at.isoformat())
        return self.client.patch(reverse("lead-detail", args=[self.lead.id]), body, format="json")

    def test_staff_updates_allowed_fields(self):
        self.auth(self.staff)
        response = self.patch(name="Mohammed K", location="Tirur")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["location"], "Tirur")

    def test_staff_may_set_pipeline_only_while_default(self):
        self.auth(self.staff)
        response = self.patch(pipeline=pipeline("Meta Ads").id)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()["pipeline_is_default"])
        self.assertError(self.patch(pipeline=pipeline("Seminar").id), 403, "PERMISSION_DENIED")

    def test_staff_cannot_change_phone_but_admin_can(self):
        self.auth(self.staff)
        self.assertError(self.patch(phone="+919000000002"), 403, "PERMISSION_DENIED")
        # The same number written differently is not a change.
        self.assertEqual(self.patch(phone="98765 43210").status_code, 200)

        self.auth(self.admin)
        response = self.patch(phone="9000000002")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["normalized_phone"], "+919000000002")

    def test_stale_update_is_rejected(self):
        self.auth(self.staff)
        stale = self.lead.updated_at.isoformat()
        self.assertEqual(self.patch(name="First edit").status_code, 200)
        response = self.patch(name="Second edit", updated_at=stale)
        self.assertError(response, 409, "LEAD_MODIFIED")

    def test_updated_at_is_required(self):
        self.auth(self.staff)
        response = self.client.patch(reverse("lead-detail", args=[self.lead.id]), {"name": "X"}, format="json")
        self.assertError(response, 400, "VALIDATION_ERROR")

    def test_anonymous_is_rejected(self):
        self.assertError(self.client.get(reverse("lead-list")), 401, "NOT_AUTHENTICATED")


class PipelineApiTests(BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.staff = make_staff()
        self.auth(self.admin)

    def detail(self, pk):
        return reverse("pipeline-detail", args=[pk])

    def test_list_has_the_five_starting_pipelines_default_first(self):
        make_lead(pipeline=pipeline("Webinar"))
        self.auth(self.staff)  # staff can read them for pickers and filters
        response = self.client.get(reverse("pipeline-list"))
        self.assertEqual(response.status_code, 200)
        results = response.json()["results"]
        self.assertEqual(results[0]["name"], "Direct Call")
        self.assertTrue(results[0]["is_default"])
        self.assertEqual(
            sorted(r["name"] for r in results),
            ["College Admissions", "Direct Call", "Meta Ads", "Seminar", "Webinar"],
        )
        self.assertEqual({r["name"]: r["lead_count"] for r in results}["Webinar"], 1)

    def test_admin_creates_renames_and_deletes(self):
        response = self.client.post(reverse("pipeline-list"), {"name": "  Instagram   Ads "}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        created = response.json()
        self.assertEqual(created["name"], "Instagram Ads")
        self.assertFalse(created["is_default"])
        self.assertEqual(created["lead_count"], 0)

        response = self.client.patch(self.detail(created["id"]), {"name": "Instagram"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["name"], "Instagram")

        response = self.client.delete(self.detail(created["id"]))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Pipeline.objects.filter(pk=created["id"]).exists())

    def test_names_are_unique_ignoring_case(self):
        response = self.client.post(reverse("pipeline-list"), {"name": "webinar"}, format="json")
        self.assertError(response, 400, "VALIDATION_ERROR")
        self.assertIn("name", response.json()["error"]["details"])
        seminar = pipeline("Seminar")
        response = self.client.patch(self.detail(seminar.id), {"name": "WEBINAR"}, format="json")
        self.assertError(response, 400, "VALIDATION_ERROR")
        # Changing only the case of its own name is fine.
        response = self.client.patch(self.detail(seminar.id), {"name": "SEMINAR"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)

    def test_blank_name_and_unknown_fields_rejected(self):
        self.assertError(self.client.post(reverse("pipeline-list"), {"name": "   "}, format="json"), 400, "VALIDATION_ERROR")
        response = self.client.post(reverse("pipeline-list"), {"name": "X", "is_default": True}, format="json")
        self.assertError(response, 400, "VALIDATION_ERROR")

    def test_pipeline_with_customers_cannot_be_deleted(self):
        webinar = pipeline("Webinar")
        make_lead(pipeline=webinar)
        response = self.client.delete(self.detail(webinar.id))
        self.assertError(response, 409, "PIPELINE_IN_USE")
        self.assertEqual(response.json()["error"]["details"]["lead_count"], 1)
        self.assertTrue(Pipeline.objects.filter(pk=webinar.id).exists())

    def test_default_pipeline_can_be_renamed_not_deleted(self):
        default = Pipeline.objects.get(is_default=True)
        self.assertError(self.client.delete(self.detail(default.id)), 409, "DEFAULT_PIPELINE")
        response = self.client.patch(self.detail(default.id), {"name": "Phone call"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["is_default"])

    def test_staff_cannot_change_pipelines(self):
        self.auth(self.staff)
        webinar = pipeline("Webinar")
        self.assertError(self.client.post(reverse("pipeline-list"), {"name": "X"}, format="json"), 403, "PERMISSION_DENIED")
        self.assertError(self.client.patch(self.detail(webinar.id), {"name": "X"}, format="json"), 403, "PERMISSION_DENIED")
        self.assertError(self.client.delete(self.detail(webinar.id)), 403, "PERMISSION_DENIED")
        self.assertEqual(self.client.get(self.detail(webinar.id)).status_code, 200)

    def test_unknown_pipeline_is_404(self):
        self.assertError(self.client.delete(self.detail(999999)), 404, "NOT_FOUND")

    def test_new_customer_gets_the_default_pipeline_and_a_new_one_can_be_used(self):
        response = self.client.post(reverse("lead-list"), {"name": "A", "phone": "9000000005"}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["pipeline_label"], "Direct Call")
        self.assertTrue(response.json()["pipeline_is_default"])

        created = self.client.post(reverse("pipeline-list"), {"name": "Referral"}, format="json").json()
        body = {"name": "B", "phone": "9000000006", "pipeline": created["id"]}
        response = self.client.post(reverse("lead-list"), body, format="json")
        self.assertEqual(response.json()["pipeline_label"], "Referral")

        body = {"name": "C", "phone": "9000000007", "pipeline": 999999}
        self.assertError(self.client.post(reverse("lead-list"), body, format="json"), 400, "VALIDATION_ERROR")


class LeadOtherDetailApiTests(BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.staff = make_staff()
        self.auth(self.staff)

    def test_create_with_other_details_and_list_stays_light(self):
        response = self.client.post(
            reverse("lead-list"),
            {
                "name": "Mohammed",
                "phone": "98765 43210",
                "other_details": [
                    {"key": "  Father   Name ", "value": " Abdul Rahman "},
                    {"key": "Mother Name", "value": "Fathima"},
                ],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(
            [(d["key"], d["value"]) for d in body["other_details"]],
            [("Father Name", "Abdul Rahman"), ("Mother Name", "Fathima")],
        )

        listed = self.client.get(reverse("lead-list")).json()["results"][0]
        self.assertNotIn("other_details", listed)

        detail = self.client.get(reverse("lead-detail", args=[body["id"]])).json()
        self.assertEqual(len(detail["other_details"]), 2)

    def test_create_rejects_duplicate_or_blank_other_details(self):
        dup = self.client.post(
            reverse("lead-list"),
            {
                "name": "A",
                "phone": "9000000010",
                "other_details": [
                    {"key": "Father Name", "value": "Ali"},
                    {"key": "father name", "value": "Babu"},
                ],
            },
            format="json",
        )
        self.assertError(dup, 400, "VALIDATION_ERROR")
        self.assertIn("other_details", dup.json()["error"]["details"])

        blank = self.client.post(
            reverse("lead-list"),
            {
                "name": "B",
                "phone": "9000000011",
                "other_details": [{"key": "   ", "value": "Ali"}],
            },
            format="json",
        )
        self.assertError(blank, 400, "VALIDATION_ERROR")

    def test_patch_omitting_other_details_preserves_them_and_sync_updates_atomically(self):
        lead = make_lead("Mohammed")
        father = LeadOtherDetail.objects.create(lead=lead, key="Father Name", value="Ali")
        LeadOtherDetail.objects.create(lead=lead, key="Mother Name", value="Amina")

        # Omitting other_details leaves existing rows untouched.
        lead.refresh_from_db()
        res = self.client.patch(
            reverse("lead-detail", args=[lead.id]),
            {"location": "Calicut", "updated_at": lead.updated_at.isoformat()},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(len(res.json()["other_details"]), 2)

        # Updating syncs rows (keeps father's id, drops mother, adds guardian) and bumps updated_at.
        lead.refresh_from_db()
        stale_updated_at = lead.updated_at.isoformat()
        res = self.client.patch(
            reverse("lead-detail", args=[lead.id]),
            {
                "updated_at": stale_updated_at,
                "other_details": [
                    {"key": "Father name", "value": "Ali K"},
                    {"key": "Guardian", "value": "Hassan"},
                ],
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        rows = res.json()["other_details"]
        self.assertEqual([(r["key"], r["value"]) for r in rows], [("Father name", "Ali K"), ("Guardian", "Hassan")])
        self.assertEqual(rows[0]["id"], father.id)

        # Old updated_at is now rejected (409 LEAD_MODIFIED).
        stale_res = self.client.patch(
            reverse("lead-detail", args=[lead.id]),
            {"updated_at": stale_updated_at, "other_details": []},
            format="json",
        )
        self.assertError(stale_res, 409, "LEAD_MODIFIED")

        # Empty list clears all rows.
        lead.refresh_from_db()
        clear_res = self.client.patch(
            reverse("lead-detail", args=[lead.id]),
            {"updated_at": lead.updated_at.isoformat(), "other_details": []},
            format="json",
        )
        self.assertEqual(clear_res.status_code, 200, clear_res.content)
        self.assertEqual(clear_res.json()["other_details"], [])
        self.assertEqual(LeadOtherDetail.objects.filter(lead=lead).count(), 0)

    def test_unknown_field_inside_other_details_item_rejected(self):
        res = self.client.post(
            reverse("lead-list"),
            {
                "name": "C",
                "phone": "9000000012",
                "other_details": [{"key": "Father Name", "value": "Ali", "extra": "nope"}],
            },
            format="json",
        )
        self.assertError(res, 400, "VALIDATION_ERROR")
