from django.urls import path

from calls.views import (
    CallAnswerAPIView,
    CallCompleteAPIView,
    CallDetailAPIView,
    CallEndAPIView,
    CallerDetailsAPIView,
    CallerLookupAPIView,
    CallListAPIView,
    CallStartAPIView,
    CallStatsAPIView,
    CallTimelineAPIView,
    PipelineStatsAPIView,
    StaffStatsAPIView,
)


urlpatterns = [
    # Incoming-call lookup
    path("caller/lookup/", CallerLookupAPIView.as_view(), name="caller-lookup"),
    # Call history and lifecycle
    path("calls/", CallListAPIView.as_view(), name="call-list"),
    path("calls/start/", CallStartAPIView.as_view(), name="call-start"),
    path("calls/<uuid:call_id>/", CallDetailAPIView.as_view(), name="call-detail"),
    path("calls/<uuid:call_id>/answer/", CallAnswerAPIView.as_view(), name="call-answer"),
    path("calls/<uuid:call_id>/caller-details/", CallerDetailsAPIView.as_view(), name="call-caller-details"),
    path("calls/<uuid:call_id>/end/", CallEndAPIView.as_view(), name="call-end"),
    path("calls/<uuid:call_id>/complete/", CallCompleteAPIView.as_view(), name="call-complete"),
    # Monitoring (statistics)
    path("stats/calls/", CallStatsAPIView.as_view(), name="stats-calls"),
    path("stats/calls/timeline/", CallTimelineAPIView.as_view(), name="stats-timeline"),
    path("stats/staff/", StaffStatsAPIView.as_view(), name="stats-staff"),
    path("stats/pipelines/", PipelineStatsAPIView.as_view(), name="stats-pipelines"),
]
