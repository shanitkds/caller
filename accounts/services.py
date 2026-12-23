"""Login, tokens and staff account management."""

from django.contrib.auth import authenticate, get_user_model
from django.db import transaction
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from core.exceptions import AccountDisabledError, InvalidCredentialsError, InvalidTokenError
from core.permissions import Role


User = get_user_model()


# Authentication

def issue_tokens(user):
    """Create a refresh/access pair. Both carry the user's role and name."""
    refresh = RefreshToken.for_user(user)
    refresh["role"] = user.role
    refresh["name"] = user.name
    return {"access": str(refresh.access_token), "refresh": str(refresh)}


def login(request, password, email=None, username=None):
    """Check the credentials (email or username, plus password) and return (user, tokens).

    Email is the normal way to sign in; the match ignores case.
    """
    if email:
        existing = User.objects.filter(email__iexact=email.strip()).first()
    else:
        existing = User.objects.filter(username__iexact=username).first()
    user = None
    if existing:
        user = authenticate(request, username=existing.username, password=password)
    if user is None:
        # Tell a deactivated user why, but only if the password was right.
        if existing and not existing.is_active and existing.check_password(password):
            raise AccountDisabledError()
        raise InvalidCredentialsError()
    return user, issue_tokens(user)


def refresh_tokens(refresh_token):
    """Rotate a refresh token. The old one is blacklisted."""
    serializer = TokenRefreshSerializer(data={"refresh": refresh_token})
    try:
        serializer.is_valid(raise_exception=True)
    except (TokenError, User.DoesNotExist) as exc:
        raise InvalidTokenError() from exc
    return serializer.validated_data


def logout(user, refresh_token):
    """Blacklist the given refresh token, which must belong to the user."""
    try:
        token = RefreshToken(refresh_token)
    except TokenError as exc:
        raise InvalidTokenError() from exc
    if str(token.payload.get("user_id")) != str(user.pk):
        raise InvalidTokenError()
    token.blacklist()


def revoke_all_tokens(user):
    """Blacklist every refresh token the user still holds."""
    tokens = OutstandingToken.objects.filter(user=user, blacklistedtoken__isnull=True)
    BlacklistedToken.objects.bulk_create(
        [BlacklistedToken(token=token) for token in tokens], ignore_conflicts=True
    )


# Staff management (Admin only, enforced in the views)

def staff_queryset():
    """Only STAFF accounts are managed through the API; admins are never exposed."""
    return User.objects.filter(role=Role.STAFF)


@transaction.atomic
def create_staff(data, created_by=None):
    """Create a STAFF account. The role cannot be chosen by the caller."""
    data = dict(data)
    password = data.pop("password")
    username = data.pop("username")
    email = data.pop("email")
    return User.objects.create_user(username=username, email=email, password=password, **data)


@transaction.atomic
def update_staff(user, data):
    data = dict(data)
    password = data.pop("password", None)
    for field, value in data.items():
        setattr(user, field, value)
    if password:
        user.set_password(password)
    user.save()
    if password:
        revoke_all_tokens(user)
    return user


@transaction.atomic
def update_staff_status(user, is_active):
    """Activate or deactivate a staff account. Deactivation logs them out everywhere."""
    user.is_active = is_active
    user.save(update_fields=["is_active", "updated_at"])
    if not is_active:
        revoke_all_tokens(user)
    return user
