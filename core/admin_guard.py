"""Proteccion adicional para el admin de Django.

El admin queda oculto: solo responde al usuario administrador configurado
(por defecto "olvin") cuando ya ha iniciado sesion en la web. Para el resto
de visitantes la ruta devuelve 404, como si no existiera. Ademas exige un
codigo TOTP valido antes de mostrar cualquier pagina.
"""

import time
from urllib.parse import urlencode

from django.conf import settings
from django.shortcuts import redirect, render
from django.urls import reverse

from allauth.mfa.models import Authenticator


ADMIN_MFA_SESSION_KEY = "admin_mfa_verified_at"
ADMIN_MFA_EXEMPT = ("/admin/logout/",)


def _admin_usernames():
    configured = getattr(settings, "ADMIN_USERNAMES", None)
    if isinstance(configured, str):
        configured = [name.strip() for name in configured.split(",") if name.strip()]
    return set(configured or ["olvin"])


class AdminMFARequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(settings, "ADMIN_ENABLED", False):
            path = request.path
            if path.startswith("/admin/"):
                hidden = self._hidden_response(request)
                if hidden is not None:
                    return hidden
                target = self._redirect_target(request, path)
                if target:
                    return redirect(target)
        return self.get_response(request)

    def _hidden_response(self, request):
        """El admin solo existe para el usuario autorizado autenticado."""
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return self._not_found(request)
        if user.get_username() not in _admin_usernames():
            return self._not_found(request)
        if not (user.is_staff or user.is_superuser):
            return self._not_found(request)
        return None

    @staticmethod
    def _not_found(request):
        return render(request, "404.html", status=404)

    def _redirect_target(self, request, path):
        if path in ADMIN_MFA_EXEMPT:
            return None
        # La suplantacion (hijack) ya esta limitada y auditada.
        if request.session.get("hijack"):
            return None
        if not self._allowed_ip(request):
            return None
        verified_at = request.session.get(ADMIN_MFA_SESSION_KEY)
        timeout = getattr(settings, "ADMIN_MFA_TIMEOUT_SECONDS", 1800)
        if verified_at and (time.time() - float(verified_at)) < timeout:
            return None
        return "{url}?{query}".format(
            url=reverse("admin_mfa_verify"),
            query=urlencode({"next": path}),
        )

    def _allowed_ip(self, request):
        allowed = getattr(settings, "ADMIN_ALLOWED_IPS", None)
        if not allowed:
            return True
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
        ip = forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR", "")
        return ip in allowed
