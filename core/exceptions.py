"""
Business errors and the API-wide error handler.

Every error response has one shape:

    {"error": {"code": "PHONE_ALREADY_EXISTS", "message": "...", "details": {...}}}
"""

import logging

from rest_framework import exceptions, status
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from rest_framework.views import exception_handler


logger = logging.getLogger(__name__)


# Business errors (each has a stable `code` the mobile app can switch on)

class AppError(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "ERROR"
    default_detail = "The request could not be completed."

    def __init__(self, message=None, details=None):
        super().__init__(detail=message or self.default_detail, code=self.default_code)
        self.details = details or {}


class InvalidCredentialsError(AppError):
    status_code = status.HTTP_401_UNAUTHORIZED
    default_code = "INVALID_CREDENTIALS"
    default_detail = "Invalid username or password."


class AccountDisabledError(AppError):
    status_code = status.HTTP_403_FORBIDDEN
    default_code = "ACCOUNT_DISABLED"
    default_detail = "This account has been deactivated. Contact your admin."


class InvalidTokenError(AppError):
    status_code = status.HTTP_401_UNAUTHORIZED
    default_code = "INVALID_TOKEN"
    default_detail = "The token is invalid or has expired."


class InvalidPhoneError(AppError):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "INVALID_PHONE"
    default_detail = "The phone number is not valid."


class PhoneAlreadyExistsError(AppError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "PHONE_ALREADY_EXISTS"
    default_detail = (
        "A customer with this phone number already exists. Pick the existing "
        "customer, or send confirm_shared_phone=true to add another person on this number."
    )


class LeadModifiedError(AppError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "LEAD_MODIFIED"
    default_detail = "This customer was changed by someone else. Reload and try again."


class InvalidCallTransitionError(AppError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "INVALID_CALL_TRANSITION"
    default_detail = "This action is not allowed in the call's current state."


class PipelineInUseError(AppError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "PIPELINE_IN_USE"
    default_detail = "This pipeline still has customers. Move them to another pipeline first."


class DefaultPipelineError(AppError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "DEFAULT_PIPELINE"
    default_detail = "The default pipeline cannot be deleted. You can rename it."


class FieldNotEditableError(AppError):
    status_code = status.HTTP_403_FORBIDDEN
    default_code = "PERMISSION_DENIED"
    default_detail = "You are not allowed to change some of these fields."


# Error handler (set as EXCEPTION_HANDLER in settings)

STATUS_CODES = {
    status.HTTP_400_BAD_REQUEST: "BAD_REQUEST",
    status.HTTP_401_UNAUTHORIZED: "NOT_AUTHENTICATED",
    status.HTTP_403_FORBIDDEN: "PERMISSION_DENIED",
    status.HTTP_404_NOT_FOUND: "NOT_FOUND",
    status.HTTP_405_METHOD_NOT_ALLOWED: "METHOD_NOT_ALLOWED",
    status.HTTP_409_CONFLICT: "CONFLICT",
    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: "UNSUPPORTED_MEDIA_TYPE",
    status.HTTP_429_TOO_MANY_REQUESTS: "THROTTLED",
}


def _error(code, message, details, http_status, headers=None):
    body = {"error": {"code": code, "message": message, "details": details or {}}}
    return Response(body, status=http_status, headers=headers)


def _message_from(data):
    if isinstance(data, dict) and "detail" in data:
        return str(data["detail"])
    if isinstance(data, (list, tuple)) and data:
        return str(data[0])
    return str(data)


def custom_exception_handler(exc, context):
    response = exception_handler(exc, context)

    if response is None:
        # Unexpected error: log the traceback, never send it to the client.
        logger.exception("Unhandled API error", exc_info=exc)
        return _error(
            "SERVER_ERROR",
            "Something went wrong. Please try again.",
            None,
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    headers = {key: value for key, value in response.items()}

    if isinstance(exc, AppError):
        return _error(exc.default_code, str(exc.detail), exc.details, response.status_code, headers)

    if isinstance(exc, exceptions.ValidationError):
        return _error("VALIDATION_ERROR", "Invalid input.", response.data, response.status_code, headers)

    if isinstance(exc, exceptions.Throttled):
        return _error(
            "THROTTLED",
            "Too many requests. Please slow down.",
            {"retry_after_seconds": exc.wait},
            response.status_code,
            headers,
        )

    code = STATUS_CODES.get(response.status_code, "ERROR")
    return _error(code, _message_from(response.data), None, response.status_code, headers)
