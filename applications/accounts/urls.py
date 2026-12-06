# applications/accounts/urls.py
from django.urls import path, include
from .views import (
    dashboard_view, profile_view, register, signup_activate, signup_complete, signup_requested,
)

app_name = "accounts"

urlpatterns = [
    path("dashboard/", dashboard_view, name="dashboard"),
    path("profile/", profile_view, name="profile"),
    path("register/", register, name="register"),
    path("signup/complete/", signup_complete, name="signup_complete"),
    path("signup/requested/", signup_requested, name="signup_requested"),
    path("signup/activate/<str:token>/", signup_activate, name="signup_activate"),
    path("", include("allauth.urls")),  # login/logout/signup/google
]
