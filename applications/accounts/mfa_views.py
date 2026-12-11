import time

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme

from allauth.mfa.models import Authenticator
from allauth.mfa.base.views import IndexView
from allauth.mfa.totp.views import ActivateTOTPView as AllauthActivateTOTPView

from core.admin_guard import ADMIN_MFA_SESSION_KEY
from core.mfa_middleware import MFARequiredMiddleware

ADMIN_MFA_MAX_FAILS = 5
ADMIN_MFA_LOCK_SECONDS = 900


@login_required
def admin_mfa_verify(request):
    """Segundo factor para entrar en el admin de Django."""
    user = request.user
    if not (user.is_staff or user.is_superuser):
        raise PermissionDenied

    next_url = request.GET.get("next") or "/admin/"
    if not next_url.startswith("/admin/") or not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_url = "/admin/"

    authenticators = Authenticator.objects.filter(user=user).exclude(
        type=Authenticator.Type.WEBAUTHN
    )
    has_totp = authenticators.filter(type=Authenticator.Type.TOTP).exists()
    context = {"has_totp": has_totp, "next_url": next_url, "error": "", "locked": False}

    if not has_totp:
        return render(request, "mfa/admin_verify.html", context)

    lock_until = request.session.get("admin_mfa_lock_until", 0)
    if lock_until and time.time() < lock_until:
        context["locked"] = True
        return render(request, "mfa/admin_verify.html", context)

    if request.method == "POST":
        code = (request.POST.get("code") or "").strip()
        valid = False
        for authenticator in authenticators:
            try:
                if authenticator.wrap().validate_code(code):
                    valid = True
                    break
            except Exception:
                continue
        if valid:
            request.session[ADMIN_MFA_SESSION_KEY] = time.time()
            request.session.pop("admin_mfa_fails", None)
            request.session.pop("admin_mfa_lock_until", None)
            return redirect(next_url)

        fails = request.session.get("admin_mfa_fails", 0) + 1
        request.session["admin_mfa_fails"] = fails
        if fails >= ADMIN_MFA_MAX_FAILS:
            request.session["admin_mfa_fails"] = 0
            request.session["admin_mfa_lock_until"] = time.time() + ADMIN_MFA_LOCK_SECONDS
            context["locked"] = True
        else:
            context["error"] = "Código incorrecto. Inténtalo de nuevo."

    return render(request, "mfa/admin_verify.html", context)


@login_required
def recommend_mfa(request):
    """Recomienda activar el 2FA una vez por sesion, con opcion de saltar."""
    next_url = request.GET.get("next") or reverse_lazy("accounts:profile")
    if not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_url = reverse_lazy("accounts:profile")
    if request.method == "POST":
        request.session[MFARequiredMiddleware.RECOMMEND_SESSION_KEY] = True
        return redirect(next_url)
    return render(request, "mfa/recommend.html", {"next_url": next_url})


class MFAIndexView(IndexView):
    """Pagina de seguridad integrada en el panel/perfil del usuario."""

    def get_context_data(self, **kwargs):
        ret = super().get_context_data(**kwargs)
        ret["base_template"] = (
            "gestor/layout.html" if self.request.user.is_staff else "base.html"
        )
        return ret


class ActivateTOTPView(AllauthActivateTOTPView):
    """Tras activar el autenticador volvemos a la configuracion.

    Evita la pantalla intermedia de codigos de recuperacion; siguen
    disponibles desde la pagina de seguridad.
    """

    def get_success_url(self):
        return reverse_lazy("accounts:profile")


mfa_index = MFAIndexView.as_view()
totp_activate = ActivateTOTPView.as_view()
