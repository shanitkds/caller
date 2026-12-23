"""Caller lookup, call history / lifecycle and monitoring (statistics) endpoints."""

from django.db import transaction
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle, UserRateThrottle

from calls import realtime, services
from calls.serializers import (
    CallAnswerSerializer,
    CallCompleteSerializer,
    CallEndSerializer,
    CallHistorySerializer,
    CallListQuerySerializer,
    CallLookupSerializer,
    CallPerNumberSerializer,
    CallStartSerializer,
    StatsQuerySerializer,
    caller_details_payload,
    lookup_payload,
)
from calls.services import calls_for, filter_calls
from core.permissions import CanAccessCall, IsAdmin, IsAdminOrStaff, IsCallOwner
from core.views import BaseAPIView
from leads import services as lead_services


class CallerLookupAPIView(BaseAPIView):
    """
    GET /api/caller/lookup/?phone=+919876543210

    The fast incoming-call lookup: returns EXISTING_USER, NEW_USER or
    MULTIPLE_MATCHES with only the fields the popup needs.
    """

    permission_classes = [IsAuthenticated, IsAdminOrStaff]
    throttle_classes = [ScopedRateThrottle, UserRateThrottle]
    throttle_scope = "lookup"

    @extend_schema(
        tags=["calls"],
        parameters=[CallLookupSerializer],
        responses=OpenApiTypes.OBJECT,
        description="status is EXISTING_USER (with customer), NEW_USER, or MULTIPLE_MATCHES (with results).",
    )
    def get(self, request):
        query = CallLookupSerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        lookup = lead_services.find_customer_by_phone(query.validated_data["phone"])
        return Response(lookup_payload(lookup))


class CallStartAPIView(BaseAPIView):
    """
    POST /api/calls/start/

    Records the call (RINGING) and returns the caller lookup in the same
    response. Resending the same unique_call_id returns 200 with the same call.
    """

    permission_classes = [IsAuthenticated, IsAdminOrStaff]
    throttle_classes = [ScopedRateThrottle, UserRateThrottle]
    throttle_scope = "lookup"

    @extend_schema(
        tags=["calls"],
        request=CallStartSerializer,
        responses={
            201: inline_serializer("CallStartResponse", {"call": CallHistorySerializer(), "lookup": serializers.JSONField()}),
            200: OpenApiTypes.OBJECT,
        },
    )
    def post(self, request):
        serializer = CallStartSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        call, created, lookup = services.start_call(request.user, **serializer.validated_data)
        body = {"call": CallHistorySerializer(call).data, "lookup": lookup_payload(lookup)}
        return Response(body, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class _CallEventAPIView(BaseAPIView):
    """Shared setup for answer/end/complete: only the call's owner may use them."""

    permission_classes = [IsAuthenticated, IsAdminOrStaff, CanAccessCall, IsCallOwner]

    def get_call(self, call_id):
        return self.get_object(calls_for(self.request.user), unique_call_id=call_id)

    def respond(self, call):
        call = calls_for(self.request.user).get(pk=call.pk)
        return Response(CallHistorySerializer(call).data)


class CallAnswerAPIView(_CallEventAPIView):
    """POST /api/calls/{unique_call_id}/answer/"""

    @extend_schema(tags=["calls"], request=CallAnswerSerializer, responses=CallHistorySerializer)
    def post(self, request, call_id):
        call = self.get_call(call_id)
        serializer = CallAnswerSerializer(data=request.data, context={"call": call})
        serializer.is_valid(raise_exception=True)
        answered = services.answer_call(call, serializer.validated_data["call_answered_at"])
        # The caller's details go to the phone's WebSocket for the popup.
        transaction.on_commit(lambda: realtime.push_caller_details(answered))
        return self.respond(answered)


class CallerDetailsAPIView(BaseAPIView):
    """
    GET /api/calls/{unique_call_id}/caller-details/

    The caller-details popup over HTTP: the same data the WebSocket pushes
    when the call is answered (the fallback when the socket is down).
    """

    permission_classes = [IsAuthenticated, IsAdminOrStaff, CanAccessCall]
    throttle_classes = [ScopedRateThrottle, UserRateThrottle]
    throttle_scope = "lookup"

    @extend_schema(
        tags=["calls"],
        responses=OpenApiTypes.OBJECT,
        description="status is EXISTING_USER (with customer: full details), NEW_USER, or MULTIPLE_MATCHES (with results).",
    )
    def get(self, request, call_id):
        call = self.get_object(calls_for(request.user), unique_call_id=call_id)
        return Response(caller_details_payload(call, services.caller_details_lookup(call)))


class CallEndAPIView(_CallEventAPIView):
    """POST /api/calls/{unique_call_id}/end/"""

    @extend_schema(tags=["calls"], request=CallEndSerializer, responses=CallHistorySerializer)
    def post(self, request, call_id):
        call = self.get_call(call_id)
        serializer = CallEndSerializer(data=request.data, context={"call": call})
        serializer.is_valid(raise_exception=True)
        return self.respond(services.end_call(call, **serializer.validated_data))


class CallCompleteAPIView(_CallEventAPIView):
    """POST /api/calls/{unique_call_id}/complete/ : the post-call form."""

    @extend_schema(tags=["calls"], request=CallCompleteSerializer, responses=CallHistorySerializer)
    def post(self, request, call_id):
        call = self.get_call(call_id)
        serializer = CallCompleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return self.respond(services.complete_call(call, serializer.validated_data, request.user))


class CallListAPIView(BaseAPIView):
    """
    GET /api/calls/  (Admin: all calls, Staff: own calls)

    ?status=FORM_PENDING lists forms still to fill in.
    ?follow_up=pending|overdue|today|upcoming lists open follow-ups.
    ?per_number=true shows each phone number once: its newest call, with
    number_call_count. Calls are still stored one record each.
    """

    permission_classes = [IsAuthenticated, IsAdminOrStaff]

    @extend_schema(tags=["calls"], parameters=[CallListQuerySerializer], responses=CallHistorySerializer(many=True))
    def get(self, request):
        query = CallListQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        queryset = filter_calls(calls_for(request.user), query.validated_data, request.user)
        serializer = CallPerNumberSerializer if query.validated_data["per_number"] else CallHistorySerializer
        return self.paginated_response(queryset, serializer)


class CallDetailAPIView(BaseAPIView):
    """GET /api/calls/{unique_call_id}/"""

    permission_classes = [IsAuthenticated, IsAdminOrStaff, CanAccessCall]

    @extend_schema(tags=["calls"], responses=CallHistorySerializer)
    def get(self, request, call_id):
        call = self.get_object(calls_for(request.user), unique_call_id=call_id)
        return Response(CallHistorySerializer(call).data)


# Statistics endpoints (calculated from existing calls and customers).


class _StatsAPIView(BaseAPIView):
    def get_query(self):
        query = StatsQuerySerializer(data=self.request.query_params)
        query.is_valid(raise_exception=True)
        return query.validated_data

    @staticmethod
    def period(query):
        return {"date_from": query["date_from"].isoformat(), "date_to": query["date_to"].isoformat()}


class CallStatsAPIView(_StatsAPIView):
    """GET /api/stats/calls/ : Admin sees everyone's calls, Staff their own."""

    permission_classes = [IsAuthenticated, IsAdminOrStaff]

    @extend_schema(tags=["stats"], parameters=[StatsQuerySerializer], responses=OpenApiTypes.OBJECT)
    def get(self, request):
        query = self.get_query()
        stats = services.get_call_statistics(request.user, query["date_from"], query["date_to"])
        return Response({**self.period(query), **stats})


class CallTimelineAPIView(_StatsAPIView):
    """GET /api/stats/calls/timeline/?group=day|month"""

    permission_classes = [IsAuthenticated, IsAdminOrStaff]

    @extend_schema(tags=["stats"], parameters=[StatsQuerySerializer], responses=OpenApiTypes.OBJECT)
    def get(self, request):
        query = self.get_query()
        results = services.get_call_timeline(
            request.user, query["date_from"], query["date_to"], query["group"]
        )
        return Response({**self.period(query), "group": query["group"], "results": results})


class StaffStatsAPIView(_StatsAPIView):
    """GET /api/stats/staff/ : per staff member (Admin only)."""

    permission_classes = [IsAuthenticated, IsAdmin]

    @extend_schema(tags=["stats"], parameters=[StatsQuerySerializer], responses=OpenApiTypes.OBJECT)
    def get(self, request):
        query = self.get_query()
        results = services.get_staff_call_statistics(query["date_from"], query["date_to"])
        return Response({**self.period(query), "results": results})


class PipelineStatsAPIView(BaseAPIView):
    """GET /api/stats/pipelines/ : customers per pipeline (Admin only)."""

    permission_classes = [IsAuthenticated, IsAdmin]

    @extend_schema(tags=["stats"], responses=OpenApiTypes.OBJECT)
    def get(self, request):
        return Response({"results": services.get_pipeline_statistics()})
