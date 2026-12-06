"""
Avisos e informes emitidos (modelo Notification) para la vista del gestor.
"""
from django.db.models import Count, Max, Q

from applications.investors.models import Notification

TEMPLATE_ICONS = {
    "MONTHLY": "bi-file-earmark-bar-graph",
    "ASSETS": "bi-pie-chart",
    "WELCOME": "bi-stars",
    "BUY_REPORT": "bi-arrow-down-left",
    "SELL_REPORT": "bi-arrow-up-right",
    "GENERAL": "bi-megaphone",
    "CUSTOM": "bi-calendar-range",
}


def report_list(investor=None):
    """Avisos del inversor (o de todos, si no se indica), del mas reciente al mas antiguo."""
    qs = Notification.objects.select_related("investor__user").order_by("-created_at")
    if investor is not None:
        qs = qs.filter(investor=investor)
    rows = list(qs)
    for n in rows:
        n.icon = TEMPLATE_ICONS.get(n.template, "bi-megaphone")
    return rows


def report_stats(investor=None) -> dict:
    qs = Notification.objects.all()
    if investor is not None:
        qs = qs.filter(investor=investor)
    return qs.aggregate(
        total=Count("id"),
        sent=Count("id", filter=Q(status="SENT")),
        draft=Count("id", filter=Q(status="DRAFT")),
        error=Count("id", filter=Q(status="ERROR")),
        last_sent=Max("created_at", filter=Q(status="SENT")),
    )


# Opciones de la pantalla "Emitir nuevo aviso". `value` es lo que espera la
# vista notification_create; `template` es el tipo con que se guarda el aviso.
CREATE_OPTIONS = [
    {
        "value": "INFO", "template": "WELCOME", "icon": "bi-stars", "staff_only": True,
        "title": "Aviso informativo",
        "desc": "Documento de bienvenida con la aportación, la comisión de entrada y las participaciones recibidas.",
    },
    {
        "value": "MONTHLY_REPORT", "template": "MONTHLY", "icon": "bi-file-earmark-bar-graph", "staff_only": False,
        "title": "Informe mensual",
        "desc": "Resumen del mes con capital, rendimiento y valor liquidativo.",
    },
    {
        "value": "BUY_REPORT", "template": "BUY_REPORT", "icon": "bi-arrow-down-left", "staff_only": False,
        "title": "Reporte de compra",
        "desc": "Confirmación de una suscripción concreta, con fecha seleccionable.",
    },
    {
        "value": "SELL_REPORT", "template": "SELL_REPORT", "icon": "bi-arrow-up-right", "staff_only": False,
        "title": "Reporte de venta",
        "desc": "Confirmación de un reembolso concreto, con fecha seleccionable.",
    },
    {
        "value": "CUSTOM", "template": "CUSTOM", "icon": "bi-calendar-range", "staff_only": False,
        "title": "Informe personalizado",
        "desc": "Tu posición entre las fechas que elijas: valor inicial y final, aportaciones, reembolsos y rendimiento.",
    },
]


def create_options(investor) -> list:
    """Opciones con contexto: ultimo aviso de ese tipo y operaciones disponibles."""
    from applications.investors.models import InvestorFundTransaction as Tx

    last_by_template = dict(
        Notification.objects.filter(investor=investor)
        .values_list("template")
        .annotate(last=Max("created_at"))
    )
    counts = Tx.objects.filter(investor=investor).aggregate(
        buys=Count("id", filter=Q(transaction_type=Tx.BUY)),
        sells=Count("id", filter=Q(transaction_type=Tx.SELL)),
    )
    options = []
    for opt in CREATE_OPTIONS:
        item = {**opt, "last": last_by_template.get(opt["template"]), "warning": ""}
        if opt["value"] == "BUY_REPORT":
            item["available"] = counts["buys"]
            if not counts["buys"]:
                item["warning"] = "Este inversor no tiene suscripciones registradas."
        elif opt["value"] == "SELL_REPORT":
            item["available"] = counts["sells"]
            if not counts["sells"]:
                item["warning"] = "Este inversor no tiene reembolsos registrados."
        options.append(item)
    return options
