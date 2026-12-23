"""Serializers for users, staff management and authentication."""

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from core.utils import PhoneField
from core.views import StrictFieldsMixin


User = get_user_model()


class UserSerializer(serializers.ModelSerializer):
    """Safe, read-only view of a user. Never includes the password."""

    class Meta:
        model = User
        fields = ["id", "name", "username", "email", "phone", "role", "is_active", "last_login", "created_at", "updated_at"]
        read_only_fields = fields


def _check_password(password, user):
    try:
        validate_password(password, user=user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError({"password": list(exc.messages)})


class StaffCreateSerializer(StrictFieldsMixin, serializers.Serializer):
    name = serializers.CharField(max_length=150)
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    phone = PhoneField(required=False, allow_blank=True)
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)

    def validate_username(self, value):
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError("This username is already taken.")
        return value

    def validate_email(self, value):
        value = value.lower()
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("This email is already used.")
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        probe = User(username=attrs["username"], email=attrs["email"], name=attrs["name"])
        _check_password(attrs["password"], probe)
        return attrs


class StaffUpdateSerializer(StrictFieldsMixin, serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False)
    email = serializers.EmailField(required=False)
    phone = PhoneField(required=False, allow_blank=True)
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128, required=False)

    def validate_email(self, value):
        value = value.lower()
        if User.objects.filter(email__iexact=value).exclude(pk=self.instance.pk).exists():
            raise serializers.ValidationError("This email is already used.")
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if "password" in attrs:
            _check_password(attrs["password"], self.instance)
        return attrs


class StaffStatusSerializer(StrictFieldsMixin, serializers.Serializer):
    is_active = serializers.BooleanField()


class LoginSerializer(serializers.Serializer):
    """Sign in with email + password. `username` + password still works for older app builds."""

    email = serializers.EmailField(required=False)
    username = serializers.CharField(max_length=150, required=False)
    password = serializers.CharField(max_length=128, write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        if not attrs.get("email") and not attrs.get("username"):
            raise serializers.ValidationError({"email": "This field is required."})
        return attrs


class RefreshSerializer(serializers.Serializer):
    refresh = serializers.CharField()


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField()
