from django.urls import path

from accounts.views import (
    LoginAPIView,
    LogoutAPIView,
    MeAPIView,
    RefreshAPIView,
    StaffDetailAPIView,
    StaffListCreateAPIView,
    StaffStatusAPIView,
)


urlpatterns = [
    path("auth/login/", LoginAPIView.as_view(), name="auth-login"),
    path("auth/refresh/", RefreshAPIView.as_view(), name="auth-refresh"),
    path("auth/logout/", LogoutAPIView.as_view(), name="auth-logout"),
    path("auth/me/", MeAPIView.as_view(), name="auth-me"),
    path("staff/", StaffListCreateAPIView.as_view(), name="staff-list"),
    path("staff/<int:pk>/", StaffDetailAPIView.as_view(), name="staff-detail"),
    path("staff/<int:pk>/status/", StaffStatusAPIView.as_view(), name="staff-status"),
]
