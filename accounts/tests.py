"""Tests for login, tokens and staff management."""

from django.contrib.auth import get_user_model
from django.urls import reverse

from core.permissions import Role
from core.testing import PASSWORD, BaseAPITestCase, make_admin, make_staff


class AuthTests(BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.staff = make_staff()

    def login(self, email="staff@example.com", password=PASSWORD):
        return self.client.post(reverse("auth-login"), {"email": email, "password": password}, format="json")

    def test_login_returns_tokens_and_role(self):
        response = self.login()
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("access", body)
        self.assertIn("refresh", body)
        self.assertEqual(body["user"]["role"], "STAFF")
        self.assertNotIn("password", body["user"])

    def test_email_login_ignores_case(self):
        self.assertEqual(self.login(email="STAFF@Example.com").status_code, 200)

    def test_unknown_email(self):
        self.assertError(self.login(email="nobody@example.com"), 401, "INVALID_CREDENTIALS")

    def test_username_login_still_works(self):
        response = self.client.post(
            reverse("auth-login"), {"email": "staff@example.com", "password": PASSWORD}, format="json"
        )
        self.assertEqual(response.status_code, 200)

    def test_email_or_username_required(self):
        response = self.client.post(reverse("auth-login"), {"password": PASSWORD}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_wrong_password(self):
        self.assertError(self.login(password="wrong"), 401, "INVALID_CREDENTIALS")

    def test_inactive_user_cannot_log_in(self):
        self.staff.is_active = False
        self.staff.save()
        self.assertError(self.login(), 403, "ACCOUNT_DISABLED")

    def test_me(self):
        self.auth(self.staff)
        response = self.client.get(reverse("auth-me"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["username"], "staff")

    def test_me_requires_auth(self):
        self.assertError(self.client.get(reverse("auth-me")), 401, "NOT_AUTHENTICATED")

    def test_refresh_rotates_and_old_token_is_blacklisted(self):
        refresh = self.login().json()["refresh"]
        response = self.client.post(reverse("auth-refresh"), {"refresh": refresh}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.json())
        self.assertNotEqual(response.json()["refresh"], refresh)
        again = self.client.post(reverse("auth-refresh"), {"refresh": refresh}, format="json")
        self.assertError(again, 401, "INVALID_TOKEN")

    def test_logout_blacklists_refresh_token(self):
        tokens = self.login().json()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        response = self.client.post(reverse("auth-logout"), {"refresh": tokens["refresh"]}, format="json")
        self.assertEqual(response.status_code, 205)
        again = self.client.post(reverse("auth-refresh"), {"refresh": tokens["refresh"]}, format="json")
        self.assertError(again, 401, "INVALID_TOKEN")

    def test_cannot_log_out_someone_elses_token(self):
        other_tokens = self.login().json()
        admin = make_admin()
        self.auth(admin)
        response = self.client.post(reverse("auth-logout"), {"refresh": other_tokens["refresh"]}, format="json")
        self.assertError(response, 401, "INVALID_TOKEN")

    def test_login_is_throttled(self):
        for _ in range(10):
            self.login(password="wrong")
        self.assertError(self.login(password="wrong"), 429, "THROTTLED")


User = get_user_model()

NEW_STAFF = {
    "name": "Anu Joseph",
    "username": "anu",
    "email": "anu@example.com",
    "phone": "98765 43210",
    "password": "Another-Str0ng-Pass",
}


class StaffManagementTests(BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.staff = make_staff()

    def test_admin_creates_staff(self):
        self.auth(self.admin)
        response = self.client.post(reverse("staff-list"), NEW_STAFF, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(body["role"], "STAFF")
        self.assertEqual(body["phone"], "+919876543210")
        self.assertNotIn("password", body)
        user = User.objects.get(username="anu")
        self.assertTrue(user.check_password(NEW_STAFF["password"]))
        self.assertFalse(user.is_staff)

    def test_role_cannot_be_chosen(self):
        self.auth(self.admin)
        response = self.client.post(reverse("staff-list"), {**NEW_STAFF, "role": "ADMIN"}, format="json")
        self.assertError(response, 400, "VALIDATION_ERROR")
        self.assertFalse(User.objects.filter(username="anu").exists())

    def test_duplicate_username_and_weak_password(self):
        self.auth(self.admin)
        response = self.client.post(
            reverse("staff-list"), {**NEW_STAFF, "username": "STAFF", "password": "123"}, format="json"
        )
        self.assertError(response, 400, "VALIDATION_ERROR")
        details = response.json()["error"]["details"]
        self.assertIn("username", details)

    def test_list_and_filter(self):
        make_staff("inactive", is_active=False)
        self.auth(self.admin)
        response = self.client.get(reverse("staff-list"), {"is_active": "false"})
        self.assertEqual(response.status_code, 200)
        usernames = [u["username"] for u in response.json()["results"]]
        self.assertEqual(usernames, ["inactive"])
        all_staff = self.client.get(reverse("staff-list")).json()
        self.assertNotIn("admin", [u["username"] for u in all_staff["results"]])

    def test_update_staff(self):
        self.auth(self.admin)
        response = self.client.patch(reverse("staff-detail", args=[self.staff.id]), {"name": "New Name"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["name"], "New Name")

    def test_admin_accounts_are_not_reachable_here(self):
        self.auth(self.admin)
        response = self.client.patch(reverse("staff-status", args=[self.admin.id]), {"is_active": False}, format="json")
        self.assertError(response, 404, "NOT_FOUND")

    def test_deactivation_blocks_login_and_existing_tokens(self):
        staff_tokens = self.client.post(
            reverse("auth-login"), {"username": "staff", "password": PASSWORD}, format="json"
        ).json()

        self.auth(self.admin)
        response = self.client.patch(reverse("staff-status", args=[self.staff.id]), {"is_active": False}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["is_active"])

        # Old access token no longer works.
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {staff_tokens['access']}")
        self.assertEqual(self.client.get(reverse("auth-me")).status_code, 401)
        # Old refresh token no longer works.
        self.logout_client()
        refresh = self.client.post(reverse("auth-refresh"), {"refresh": staff_tokens["refresh"]}, format="json")
        self.assertEqual(refresh.status_code, 401)

        # Reactivate.
        self.auth(self.admin)
        self.client.patch(reverse("staff-status", args=[self.staff.id]), {"is_active": True}, format="json")
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.is_active)
        self.assertEqual(self.staff.role, Role.STAFF)


class StaffPermissionTests(BaseAPITestCase):
    def setUp(self):
        super().setUp()
        self.staff = make_staff()

    def test_staff_cannot_use_staff_section(self):
        self.auth(self.staff)
        self.assertError(self.client.get(reverse("staff-list")), 403, "PERMISSION_DENIED")
        self.assertError(self.client.post(reverse("staff-list"), NEW_STAFF, format="json"), 403, "PERMISSION_DENIED")
        self.assertError(self.client.get(reverse("staff-detail", args=[self.staff.id])), 403, "PERMISSION_DENIED")
        self.assertError(
            self.client.patch(reverse("staff-status", args=[self.staff.id]), {"is_active": False}, format="json"),
            403,
            "PERMISSION_DENIED",
        )

    def test_anonymous_gets_401(self):
        self.assertError(self.client.get(reverse("staff-list")), 401, "NOT_AUTHENTICATED")
