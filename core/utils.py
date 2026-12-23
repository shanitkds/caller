"""Shared helpers: phone numbers, dates and pagination."""

from datetime import datetime, time, timedelta

import phonenumbers
from django.conf import settings
from django.utils import timezone
from rest_framework import serializers
from rest_framework.pagination import PageNumberPagination

from core.exceptions import InvalidPhoneError


# Phone-number normalization. Every stored and searched number goes through here.


def normalize_phone_number(raw, region=None):
    """
    Return the number in E.164 format (for example +919876543210).

    Numbers without a country code use DEFAULT_PHONE_REGION (India by default).
    Raises InvalidPhoneError if the number is empty or not a valid number.
    """
    if raw is None or not str(raw).strip():
        raise InvalidPhoneError("A phone number is required.")
    try:
        parsed = phonenumbers.parse(str(raw).strip(), region or settings.DEFAULT_PHONE_REGION)
    except phonenumbers.NumberParseException as exc:
        raise InvalidPhoneError(details={"phone": str(raw)}) from exc
    if not phonenumbers.is_valid_number(parsed):
        raise InvalidPhoneError(details={"phone": str(raw)})
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


def try_normalize_phone_number(raw, region=None):
    """Like normalize_phone_number, but return None instead of raising."""
    try:
        return normalize_phone_number(raw, region)
    except InvalidPhoneError:
        return None


def phone_search_digits(raw):
    """Digits of a partial number, for 'contains' searches (e.g. '98765')."""
    return "".join(ch for ch in str(raw or "") if ch.isdigit())


class PhoneField(serializers.CharField):
    """Serializer field: a phone number, normalized to E.164 during validation."""

    def __init__(self, **kwargs):
        kwargs.setdefault("max_length", 25)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if value == "" and self.allow_blank:
            return value
        try:
            return normalize_phone_number(value)
        except InvalidPhoneError:
            raise serializers.ValidationError("Enter a valid phone number.")


def local_today():
    """Today's date in the project time zone (Asia/Kolkata by default)."""
    return timezone.localdate()


def local_day_bounds(date_from, date_to):
    """
    Turn an inclusive local date range into an aware [start, end) datetime range.

    Filtering with `call_started_at__gte=start, __lt=end` keeps the index usable,
    unlike a `__date` lookup.
    """
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(date_from, time.min), tz)
    end = timezone.make_aware(datetime.combine(date_to + timedelta(days=1), time.min), tz)
    return start, end


class StandardPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100
