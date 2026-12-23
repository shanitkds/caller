"""Tests for phone normalization and role helpers."""

from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase, TestCase

from core import permissions as helpers
from core.exceptions import InvalidPhoneError
from core.permissions import Role
from core.testing import make_admin, make_staff
from core.utils import normalize_phone_number, try_normalize_phone_number


class PhoneNormalizationTests(SimpleTestCase):
    def test_indian_formats_normalize_to_e164(self):
        for raw in ["9876543210", "+91 98765-43210", "09876543210", "+919876543210", "0091 98765 43210"]:
            with self.subTest(raw=raw):
                self.assertEqual(normalize_phone_number(raw), "+919876543210")

    def test_foreign_number_with_country_code_is_kept(self):
        self.assertEqual(normalize_phone_number("+44 20 7946 0958"), "+442079460958")

    def test_invalid_numbers_raise(self):
        for raw in ["", None, "12345", "abc", "+91 12"]:
            with self.subTest(raw=raw):
                with self.assertRaises(InvalidPhoneError):
                    normalize_phone_number(raw)

    def test_try_normalize_returns_none(self):
        self.assertIsNone(try_normalize_phone_number("12"))


class RoleHelperTests(TestCase):
    def setUp(self):
        self.admin = make_admin()
        self.staff = make_staff()
        self.other_staff = make_staff("other")

    def test_roles(self):
        self.assertTrue(helpers.is_admin(self.admin))
        self.assertFalse(helpers.is_staff(self.admin))
        self.assertTrue(helpers.is_staff(self.staff))
        self.assertFalse(helpers.is_admin(self.staff))
        self.assertFalse(helpers.is_admin_or_staff(AnonymousUser()))

    def test_inactive_user_has_no_role(self):
        self.staff.is_active = False
        self.assertFalse(helpers.has_role(self.staff, Role.STAFF))

    def test_call_access(self):
        call = SimpleNamespace(staff_id=self.staff.id)
        self.assertTrue(helpers.can_access_call(self.admin, call))
        self.assertTrue(helpers.can_access_call(self.staff, call))
        self.assertFalse(helpers.can_access_call(self.other_staff, call))

    def test_django_admin_flag_follows_role(self):
        self.assertTrue(self.admin.is_staff)
        self.assertFalse(self.staff.is_staff)
