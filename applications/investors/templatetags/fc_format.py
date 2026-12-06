"""
Formato numerico de los documentos para el inversor: 1.234,56 (punto de miles, coma decimal).
Uso: {% load fc_format %} {{ valor|num:2 }} · {{ valor|eur }} · {{ valor|pct }} · {{ valor|signed_pct }}
"""
from decimal import Decimal, InvalidOperation

from django import template

register = template.Library()


def _fmt(value, decimals: int) -> str:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return "—"
    number = round(number, decimals)  # -0,0003 se muestra como 0,00 (sin signo)
    text = f"{abs(number):,.{decimals}f}"  # 1,234.56
    text = text.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"-{text}" if number < 0 else text


@register.filter
def num(value, decimals=2):
    if value is None or value == "":
        return "—"
    return _fmt(value, int(decimals))


@register.filter
def eur(value, decimals=2):
    if value is None or value == "":
        return "—"
    return f"{_fmt(value, int(decimals))} €"


@register.filter
def pct(value, decimals=2):
    if value is None or value == "":
        return "—"
    return f"{_fmt(value, int(decimals))} %"


@register.filter
def signed_pct(value, decimals=2):
    if value is None or value == "":
        return "—"
    sign = "+" if round(Decimal(str(value)), int(decimals)) > 0 else ""
    return f"{sign}{_fmt(value, int(decimals))} %"


@register.filter
def signed_eur(value, decimals=2):
    if value is None or value == "":
        return "—"
    sign = "+" if round(Decimal(str(value)), int(decimals)) > 0 else ""
    return f"{sign}{_fmt(value, int(decimals))} €"
