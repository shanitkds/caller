from django.urls import path

from leads.views import (
    LeadCallsAPIView,
    LeadDetailAPIView,
    LeadListCreateAPIView,
    PipelineDetailAPIView,
    PipelineListCreateAPIView,
)


urlpatterns = [
    path("leads/", LeadListCreateAPIView.as_view(), name="lead-list"),
    path("leads/<int:pk>/", LeadDetailAPIView.as_view(), name="lead-detail"),
    path("leads/<int:pk>/calls/", LeadCallsAPIView.as_view(), name="lead-calls"),
    path("pipelines/", PipelineListCreateAPIView.as_view(), name="pipeline-list"),
    path("pipelines/<int:pk>/", PipelineDetailAPIView.as_view(), name="pipeline-detail"),
]
