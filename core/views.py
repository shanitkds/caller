from django.db import connection
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.utils import StandardPagination


class StrictFieldsMixin:
    """Serializer mixin: reject request fields the serializer does not declare (e.g. `role`)."""

    def validate(self, attrs):
        initial = getattr(self, "initial_data", None)
        if isinstance(initial, dict):
            unknown = set(initial) - set(self.fields)
            if unknown:
                raise serializers.ValidationError({name: ["This field is not allowed."] for name in sorted(unknown)})
        return super().validate(attrs)


class BaseAPIView(APIView):
    """
    Base class for every API view.

    Plain APIView never runs object-level permissions by itself. get_object()
    always does, so a view cannot forget to check them.
    """

    pagination_class = StandardPagination

    def get_object(self, queryset, **lookup):
        obj = get_object_or_404(queryset, **lookup)
        self.check_object_permissions(self.request, obj)
        return obj

    def paginated_response(self, queryset, serializer_class, context=None):
        paginator = self.pagination_class()
        page = paginator.paginate_queryset(queryset, self.request, view=self)
        ctx = {"request": self.request, **(context or {})}
        data = serializer_class(page, many=True, context=ctx).data
        return paginator.get_paginated_response(data)


class HealthAPIView(APIView):
    """GET /api/health/ : public liveness check, including the database connection."""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = []

    @extend_schema(tags=["health"], auth=[], responses={200: OpenApiTypes.OBJECT, 503: OpenApiTypes.OBJECT})
    def get(self, request):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
        except Exception:
            return Response(
                {"status": "error", "database": "unavailable"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response({"status": "ok", "database": "ok"})
