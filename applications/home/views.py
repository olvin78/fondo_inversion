# Create your views here.
from django.shortcuts import render
from django.conf import settings
import logging

from django.http import Http404, JsonResponse
from django.template.defaultfilters import linebreaksbr
from django.utils.html import escape
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST
from django.views.decorators.cache import never_cache
from urllib import request as urlrequest
from urllib.parse import urlencode
import json
from core.services.email_service import send_email_brevo
from applications.funds.models import Fund, FundDiversification
from django.views.generic import TemplateView
from applications.home.services.map_data import build_map_data
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.utils.decorators import method_decorator
from .models import MapElement, MapElementType

logger = logging.getLogger(__name__)
def _performance_series(fund):
    """
    Serie publica de evolucion del fondo en base 100.
    No expone NAV ni capital reales: solo la variacion relativa.
    """
    if fund is None:
        return []

    valores = fund.valores_diarios.filter(nav__gt=0).order_by("fecha").values_list("fecha", "nav")
    series = []
    base = None
    for fecha, nav in valores:
        if base is None:
            base = nav
        series.append({"d": fecha.isoformat(), "v": round(float(nav / base * 100), 2)})
    return series


def index(request):
    # Fondo principal: el primero creado (no depender de un id concreto).
    fund = Fund.objects.order_by("id").first()
    diversification1 = FundDiversification.objects.filter(is_active=True, fund=fund)
    performance = _performance_series(fund)
    return render(request, "home/index.html", {
        "diversification1": diversification1,
        "performance_series": performance,
        "performance_start": parse_date(performance[0]["d"]) if performance else None,
        "performance_latest": parse_date(performance[-1]["d"]) if performance else None,
        "recaptcha_site_key": settings.RECAPTCHA_SITE_KEY,
    })


@require_POST
def contact_submit(request):
    token = request.POST.get("recaptcha_token", "")
    if not token:
        return JsonResponse({"error": "captcha_missing"}, status=400)

    secret_key = settings.RECAPTCHA_SECRET_KEY
    if not secret_key:
        return JsonResponse({"error": "captcha_not_configured"}, status=400)

    payload = urlencode({
        "secret": secret_key,
        "response": token,
        "remoteip": request.META.get("REMOTE_ADDR", ""),
    }).encode("utf-8")

    try:
        with urlrequest.urlopen(
            "https://www.google.com/recaptcha/api/siteverify",
            data=payload,
            timeout=10,
        ) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception:
        return JsonResponse({"error": "captcha_unavailable"}, status=400)

    score = data.get("score", 0)
    action = data.get("action", "")
    if not data.get("success") or score < settings.RECAPTCHA_THRESHOLD or action != "contact":
        return JsonResponse(
            {
                "error": "captcha_failed",
                "score": score,
                "action": action,
                "codes": data.get("error-codes", []),
            },
            status=400,
        )

    name = request.POST.get("name", "").strip()
    email = request.POST.get("email", "").strip()
    phone = request.POST.get("phone", "").strip()
    subject = request.POST.get("subject", "").strip()
    message = request.POST.get("message", "").strip()

    if not name or not email or not message:
        return JsonResponse({"error": "invalid_form"}, status=400)

    email_subject = "Nuevo mensaje de contacto desde Fondo Capital"
    # Lo que escribe el visitante se escapa: no puede inyectar HTML en el correo.
    s_name, s_email, s_phone, s_subject = (escape(v) for v in (name, email, phone, subject))
    s_message = linebreaksbr(escape(message))
    html_body = (
        "<h2>Nuevo mensaje de contacto</h2>"
        "<p>Has recibido un mensaje desde el formulario de contacto de Fondo Capital.</p>"
        "<ul>"
        f"<li><strong>Nombre:</strong> {s_name}</li>"
        f"<li><strong>Email:</strong> {s_email}</li>"
        f"<li><strong>Telefono:</strong> {s_phone}</li>"
        f"<li><strong>Asunto:</strong> {s_subject}</li>"
        "</ul>"
        f"<p><strong>Mensaje:</strong></p><p>{s_message}</p>"
    )
    text_body = (
        "Nueva solicitud de contacto\n\n"
        f"Nombre: {name}\n"
        f"Email: {email}\n"
        f"Telefono: {phone}\n"
        f"Asunto: {subject}\n\n"
        f"Mensaje:\n{message}\n"
    )

    recipients = getattr(settings, "CONTACT_RECIPIENTS", ["duarteolvin30@gmail.com"])

    try:
        send_email_brevo(
            to=recipients,
            subject=email_subject,
            html_content=html_body,
            text_content=text_body,
            reply_to=email,
        )
    except Exception:
        # El detalle queda en el log; al visitante no se le muestran errores internos.
        logger.exception("No se pudo enviar el formulario de contacto")
        return JsonResponse({"error": "email_failed"}, status=400)

    return JsonResponse({"ok": True})

class SimuladorRentabilidadView(TemplateView):
    """Simulador publico. El gestor lo ve dentro de su panel (con el menu lateral)."""
    template_name = "home/simulador-rentabilidad.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        in_panel = self.request.user.is_authenticated and self.request.user.is_staff
        context["in_panel"] = in_panel
        context["base_template"] = "gestor/layout.html" if in_panel else "base.html"
        return context


@method_decorator([login_required, never_cache], name="dispatch")
class FundMapView(TemplateView):
    """Mapa de exposicion geografica. Gestores y clientes (solo sus fondos)."""

    template_name = "home/map.html"

    def dispatch(self, request, *args, **kwargs):
        # Ademas de estar autenticado, hay que ser gestor o tener ficha de cliente.
        if not request.user.is_staff and not getattr(request.user, "investor_profile", None):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        in_panel = self.request.user.is_staff
        if in_panel:
            funds = list(Fund.objects.order_by("id"))
        else:
            investor = getattr(self.request.user, "investor_profile", None)
            funds = list(
                Fund.objects.filter(investors__investor=investor, investors__participations__gt=0)
                .distinct().order_by("id")
            )
        fund_id = self.request.GET.get("fund", "")
        if fund_id:
            fund = next((f for f in funds if str(f.pk) == fund_id), None)
            if fund is None:
                raise Http404
        else:
            fund = funds[0] if funds else None
        context["funds"] = funds
        context["fund"] = fund
        context["in_panel"] = in_panel
        context["base_template"] = "gestor/layout.html" if in_panel else "cliente/layout.html"
        map_data = build_map_data(fund, include_elements=in_panel)
        if not in_panel:
            # El cliente solo ve porcentajes: se quitan importes y cantidades.
            for position in map_data["positions"]:
                for key in ("amount", "currency", "quantity"):
                    position.pop(key, None)
        context["map_data"] = map_data
        return context


LEGAL_PAGES = {
    "aviso-de-riesgo": "Aviso de riesgo",
    "privacidad": "Política de privacidad",
    "terminos": "Términos de uso",
}


def legal(request, slug):
    """Paginas legales publicas (texto estatico en home/legal/<slug>.html)."""
    if slug not in LEGAL_PAGES:
        raise Http404
    return render(request, f"home/legal/{slug}.html", {
        "page_title": LEGAL_PAGES[slug],
        "legal_pages": LEGAL_PAGES,
        "slug": slug,
    })
