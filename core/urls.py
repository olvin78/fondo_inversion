from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from applications.accounts.views import google_login, request_signup
from applications.accounts.mfa_views import (
    mfa_index, totp_activate, recommend_mfa, admin_mfa_verify,
)

urlpatterns = [
]

if settings.ADMIN_ENABLED:
    urlpatterns += [path("admin/", admin.site.urls)]

urlpatterns += [

    # Doble factor: versiones propias integradas en la configuracion.
    path("accounts/2fa/", mfa_index, name="mfa_index"),
    path("accounts/2fa/recomendar/", recommend_mfa, name="mfa_recommend"),
    path("accounts/2fa/verificar-admin/", admin_mfa_verify, name="admin_mfa_verify"),
    path("accounts/2fa/totp/activate/", totp_activate, name="mfa_activate_totp"),

    # Home
    path("", include("applications.home.urls")),

    # Allauth (usa los templates de allauth-ui)
    path("accounts/google/login/", google_login),
    path("accounts/signup/", request_signup, name="account_signup"),
    path("accounts/", include("allauth.urls")),

    # Tus URLs de cuentas (dashboard, etc.)
    path("accounts/", include("applications.accounts.urls")),

    # Investors
    path("investors/", include("applications.investors.urls")),
    path("hijack/", include("hijack.urls")),

    # Products
    path("products/", include("applications.products.urls")),

    # Funds
    path("funds/", include("applications.funds.urls")),

]

if settings.DEBUG:
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT
    )

handler404 = "core.views.page_not_found"
