"""Auth endpoints and the single Admin-only staff section."""

from django.db.models import Q
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle

from accounts import services
from accounts.serializers import (
    LoginSerializer,
    LogoutSerializer,
    RefreshSerializer,
    StaffCreateSerializer,
    StaffStatusSerializer,
    StaffUpdateSerializer,
    UserSerializer,
)
from core.permissions import IsAdmin
from core.views import BaseAPIView


TOKEN_PAIR = {"access": serializers.CharField(), "refresh": serializers.CharField()}


class LoginAPIView(BaseAPIView):
    """POST /api/auth/login/  ->  {access, refresh, user}"""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle, AnonRateThrottle]
    throttle_scope = "login"

    @extend_schema(
        tags=["auth"],
        auth=[],
        request=LoginSerializer,
        responses=inline_serializer("LoginResponse", {**TOKEN_PAIR, "user": UserSerializer()}),
    )
    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user, tokens = services.login(request, **serializer.validated_data)
        return Response({**tokens, "user": UserSerializer(user).data})


class RefreshAPIView(BaseAPIView):
    """POST /api/auth/refresh/  ->  {access, refresh}"""

    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(tags=["auth"], auth=[], request=RefreshSerializer, responses=inline_serializer("TokenPair", TOKEN_PAIR))
    def post(self, request):
        serializer = RefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(services.refresh_tokens(serializer.validated_data["refresh"]))


class LogoutAPIView(BaseAPIView):
    """POST /api/auth/logout/  (blacklists the refresh token)"""

    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["auth"], request=LogoutSerializer, responses={205: None})
    def post(self, request):
        serializer = LogoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.logout(request.user, serializer.validated_data["refresh"])
        return Response(status=status.HTTP_205_RESET_CONTENT)


class MeAPIView(BaseAPIView):
    """GET /api/auth/me/  ->  the logged-in user, including `role`."""

    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["auth"], responses=UserSerializer)
    def get(self, request):
        return Response(UserSerializer(request.user).data)


# The single Admin-only permission section: staff accounts.


class StaffListCreateAPIView(BaseAPIView):
    """GET/POST /api/staff/"""

    permission_classes = [IsAuthenticated, IsAdmin]

    @extend_schema(
        tags=["staff"],
        parameters=[OpenApiParameter("search", str), OpenApiParameter("is_active", bool)],
        responses=UserSerializer(many=True),
    )
    def get(self, request):
        queryset = services.staff_queryset()
        search = request.query_params.get("search", "").strip()
        if search:
            queryset = queryset.filter(
                Q(name__icontains=search)
                | Q(username__icontains=search)
                | Q(email__icontains=search)
                | Q(phone__icontains=search)
            )
        is_active = request.query_params.get("is_active")
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active.lower() in ("1", "true", "yes"))
        return self.paginated_response(queryset.order_by("name"), UserSerializer)

    @extend_schema(tags=["staff"], request=StaffCreateSerializer, responses={201: UserSerializer})
    def post(self, request):
        serializer = StaffCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = services.create_staff(serializer.validated_data, created_by=request.user)
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


class StaffDetailAPIView(BaseAPIView):
    """GET/PATCH /api/staff/{id}/"""

    permission_classes = [IsAuthenticated, IsAdmin]

    @extend_schema(tags=["staff"], responses=UserSerializer)
    def get(self, request, pk):
        user = self.get_object(services.staff_queryset(), pk=pk)
        return Response(UserSerializer(user).data)

    @extend_schema(tags=["staff"], request=StaffUpdateSerializer, responses=UserSerializer)
    def patch(self, request, pk):
        user = self.get_object(services.staff_queryset(), pk=pk)
        serializer = StaffUpdateSerializer(instance=user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        user = services.update_staff(user, serializer.validated_data)
        return Response(UserSerializer(user).data)


class StaffStatusAPIView(BaseAPIView):
    """PATCH /api/staff/{id}/status/  {is_active}"""

    permission_classes = [IsAuthenticated, IsAdmin]

    @extend_schema(tags=["staff"], request=StaffStatusSerializer, responses=UserSerializer)
    def patch(self, request, pk):
        user = self.get_object(services.staff_queryset(), pk=pk)
        serializer = StaffStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = services.update_staff_status(user, serializer.validated_data["is_active"])
        return Response(UserSerializer(user).data)
