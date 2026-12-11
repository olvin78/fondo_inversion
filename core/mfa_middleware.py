from urllib.parse import urlencode

from django.conf import settings
from django.shortcuts import redirect
from django.urls import reverse

from allauth.mfa.models import Authenticator


class MFARequiredMiddleware:
    """Gestiona el doble factor tras iniciar sesion.

    - Gestores (staff): obligatorio. Si no lo tienen, se les envia a activarlo.
    - Clientes: recomendacion una vez por sesion, con opcion de saltar.
    - MFA_REQUIRED=True: obligatorio tambien para clientes.
    """

    RECOMMEND_SESSION_KEY = "mfa_recommend_dismissed"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        target = self._redirect_target(request)
        if target:
            return redirect(target)
        return self.get_response(request)

    def _redirect_target(self, request):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return None
        # No interferir con la suplantacion (hijack) ni con rutas exentas.
        if request.session.get("hijack"):
            return None
        if request.method != "GET":
            return None
        path = request.path
        # La portada publica siempre queda accesible.
        if path == "/":
            return None
        if any(path.startswith(prefix) for prefix in settings.MFA_EXEMPT_PREFIXES):
            return None
        has_totp = Authenticator.objects.filter(
            user=user, type=Authenticator.Type.TOTP
        ).exists()
        if has_totp:
            return None

        is_manager = user.is_staff or user.is_superuser
        if is_manager or getattr(settings, "MFA_REQUIRED", False):
            return reverse("mfa_activate_totp")

        # Recomendacion para clientes: solo una vez por inicio de sesion.
        if request.session.get(self.RECOMMEND_SESSION_KEY):
            return None
        return "{url}?{query}".format(
            url=reverse("mfa_recommend"),
            query=urlencode({"next": path}),
        )
