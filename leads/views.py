"""Customer endpoints."""

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from calls.serializers import CallHistorySerializer
from calls.services import calls_for_lead
from core.permissions import CanAccessLead, IsAdminOrReadOnly, IsAdminOrStaff
from core.views import BaseAPIView
from leads import services
from leads.serializers import (
    LeadCreateSerializer,
    LeadDetailSerializer,
    LeadListQuerySerializer,
    LeadSerializer,
    LeadUpdateSerializer,
    PipelineSerializer,
    PipelineWriteSerializer,
)
from leads.services import filter_leads, leads_for, with_other_details, with_summary


LEAD_PERMISSIONS = [IsAuthenticated, IsAdminOrStaff, CanAccessLead]


class LeadListCreateAPIView(BaseAPIView):
    """
    GET  /api/leads/?search=&phone=&pipeline=&location=
    POST /api/leads/
    """

    permission_classes = LEAD_PERMISSIONS

    @extend_schema(tags=["leads"], parameters=[LeadListQuerySerializer], responses=LeadSerializer(many=True))
    def get(self, request):
        query = LeadListQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        queryset = filter_leads(leads_for(request.user), query.validated_data).order_by("-created_at")
        return self.paginated_response(queryset, LeadSerializer)

    @extend_schema(tags=["leads"], request=LeadCreateSerializer, responses={201: LeadDetailSerializer})
    def post(self, request):
        serializer = LeadCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        confirm = data.pop("confirm_shared_phone")
        lead = services.create_customer(data, user=request.user, confirm_shared_phone=confirm)
        lead = with_other_details(with_summary(leads_for(request.user))).get(pk=lead.pk)
        return Response(LeadDetailSerializer(lead).data, status=status.HTTP_201_CREATED)


class LeadDetailAPIView(BaseAPIView):
    """GET/PATCH /api/leads/{id}/"""

    permission_classes = LEAD_PERMISSIONS

    @extend_schema(tags=["leads"], responses=LeadDetailSerializer)
    def get(self, request, pk):
        lead = self.get_object(with_other_details(with_summary(leads_for(request.user))), pk=pk)
        return Response(LeadDetailSerializer(lead).data)

    @extend_schema(tags=["leads"], request=LeadUpdateSerializer, responses=LeadDetailSerializer)
    def patch(self, request, pk):
        lead = self.get_object(leads_for(request.user), pk=pk)
        serializer = LeadUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        expected = data.pop("updated_at")
        services.update_customer(lead.pk, data, request.user, expected)
        lead = with_other_details(with_summary(leads_for(request.user))).get(pk=lead.pk)
        return Response(LeadDetailSerializer(lead).data)


class LeadCallsAPIView(BaseAPIView):
    """GET /api/leads/{id}/calls/ : the customer's full call history."""

    permission_classes = LEAD_PERMISSIONS

    @extend_schema(tags=["leads"], responses=CallHistorySerializer(many=True))
    def get(self, request, pk):
        lead = self.get_object(leads_for(request.user), pk=pk)
        return self.paginated_response(calls_for_lead(lead), CallHistorySerializer)


# Pipelines: everyone reads them (for pickers and filters); only Admin changes them.

PIPELINE_PERMISSIONS = [IsAuthenticated, IsAdminOrReadOnly]


class PipelineListCreateAPIView(BaseAPIView):
    """
    GET  /api/pipelines/  ->  {"results": [...]}  (all of them, default first; not paged)
    POST /api/pipelines/  {name}  (Admin only)
    """

    permission_classes = PIPELINE_PERMISSIONS

    @extend_schema(tags=["pipelines"], responses=PipelineSerializer(many=True))
    def get(self, request):
        pipelines = services.pipelines_with_counts()
        return Response({"results": PipelineSerializer(pipelines, many=True).data})

    @extend_schema(tags=["pipelines"], request=PipelineWriteSerializer, responses={201: PipelineSerializer})
    def post(self, request):
        serializer = PipelineWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pipeline = services.create_pipeline(serializer.validated_data["name"])
        pipeline = services.pipelines_with_counts().get(pk=pipeline.pk)
        return Response(PipelineSerializer(pipeline).data, status=status.HTTP_201_CREATED)


class PipelineDetailAPIView(BaseAPIView):
    """
    GET    /api/pipelines/{id}/
    PATCH  /api/pipelines/{id}/  {name}  (Admin only: rename)
    DELETE /api/pipelines/{id}/  (Admin only; 409 PIPELINE_IN_USE or DEFAULT_PIPELINE)
    """

    permission_classes = PIPELINE_PERMISSIONS

    @extend_schema(tags=["pipelines"], responses=PipelineSerializer)
    def get(self, request, pk):
        return Response(PipelineSerializer(self.get_object(services.pipelines_with_counts(), pk=pk)).data)

    @extend_schema(tags=["pipelines"], request=PipelineWriteSerializer, responses=PipelineSerializer)
    def patch(self, request, pk):
        pipeline = self.get_object(services.pipelines_with_counts(), pk=pk)
        serializer = PipelineWriteSerializer(data=request.data, context={"pipeline": pipeline})
        serializer.is_valid(raise_exception=True)
        services.rename_pipeline(pipeline, serializer.validated_data["name"])
        return Response(PipelineSerializer(services.pipelines_with_counts().get(pk=pk)).data)

    @extend_schema(tags=["pipelines"], responses={204: None})
    def delete(self, request, pk):
        pipeline = self.get_object(services.pipelines_with_counts(), pk=pk)
        services.delete_pipeline(pipeline.pk)
        return Response(status=status.HTTP_204_NO_CONTENT)
