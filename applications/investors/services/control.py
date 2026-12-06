"""
Control del fondo: comprobaciones automaticas para que todo cuadre.

Cada comprobacion devuelve Check(level, title, detail, link). Niveles:
  error  -> descuadre de datos: corregir antes de operar.
  warn   -> algo pendiente que conviene resolver.
  ok     -> comprobacion superada.
No modifica nada: solo informa.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db.models import Count, Sum
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import timezone

from applications.funds.models import Fund
from applications.funds.services import fees
import re

from applications.investors.forms import document_id_error, normalize_document_id
from applications.investors.models import Investor, InvestorFund, InvestorFundTransaction
from core.utils.decimal import round4

TOLERANCE = Decimal("0.0001")
STALE_DAYS = 7
ZERO = Decimal("0")


@dataclass
class Check:
    level: str  # error | warn | ok
    title: str
    detail: str = ""
    link: str = ""
    link_label: str = ""


def _name(user):
    return user.get_full_name() or user.username


def _positions_from_movements():
    """{(investor_id, fund_id): participaciones segun movimientos}."""
    T = InvestorFundTransaction
    totals = defaultdict(lambda: ZERO)
    rows = T.objects.values("investor_id", "fund_id", "transaction_type").annotate(p=Sum("participations"))
    for r in rows:
        sign = -1 if r["transaction_type"] == T.SELL else 1
        totals[(r["investor_id"], r["fund_id"])] += sign * (r["p"] or ZERO)
    return totals


def _check_positions(checks):
    expected = _positions_from_movements()
    stored = {(p.investor_id, p.fund_id): p for p in InvestorFund.objects.select_related("investor__user", "fund")}
    bad = []
    for key in set(expected) | set(stored):
        saved = round4(stored[key].participations) if key in stored else ZERO
        if abs(saved - round4(expected.get(key, ZERO))) > TOLERANCE:
            bad.append((key, saved, round4(expected.get(key, ZERO))))
    if bad:
        names = ", ".join(
            f"{_name(stored[k].investor.user) if k in stored else f'inversor {k[0]}'} ({s} guardadas / {e} según movimientos)"
            for k, s, e in bad[:5]
        )
        checks.append(Check("error", "Participaciones descuadradas", f"{len(bad)} posición(es): {names}. "
                            "Ejecuta `python manage.py reconcile_participations` para revisarlo."))
    else:
        checks.append(Check("ok", "Participaciones de cada inversor", "Cada posición coincide con la suma de sus movimientos."))


def _check_fund(checks, fund, today):
    fees_url = reverse("funds:fees", args=[fund.pk])
    dash_url = f"{reverse('investors:dashboard-gestor')}?fund={fund.pk}"
    total = round4(fund.total_participations)
    if abs(round4(fund.participations) - total) > TOLERANCE:
        checks.append(Check("warn", f"{fund.name}: contador de participaciones",
                            f"El fondo guarda {round4(fund.participations)} y los movimientos suman {total}. "
                            "Los cálculos usan los movimientos; el contador es solo informativo."))

    last = fund.valores_diarios.order_by("-fecha").first()
    if not last:
        checks.append(Check("error", f"{fund.name}: sin valoraciones", "Registra la primera valoración del fondo.", dash_url, "Valorar"))
        return
    if last.fecha > today:
        checks.append(Check("error", f"{fund.name}: valoración con fecha futura", f"Hay una valoración del {last.fecha:%d/%m/%Y}.", dash_url, "Revisar"))
    days = (today - last.fecha).days
    if days > STALE_DAYS:
        checks.append(Check("warn", f"{fund.name}: valoración antigua",
                            f"La última es de hace {days} días. Valora el fondo antes de cualquier suscripción o reembolso.", dash_url, "Valorar"))
    else:
        checks.append(Check("ok", f"{fund.name}: valoración al día", f"Última valoración: {last.fecha:%d/%m/%Y} ({last.nav:.4f} € por participación)."))

    later = fund.transactions.filter(created_at__date__gt=last.fecha).count()
    if later:
        checks.append(Check("warn", f"{fund.name}: movimientos posteriores a la última valoración",
                            f"{later} movimiento(s) después del {last.fecha:%d/%m/%Y}. Registra una valoración nueva para que el patrimonio los refleje.",
                            dash_url, "Valorar"))

    if fees.fee_recipient_user(fund) is None:
        checks.append(Check("error", f"{fund.name}: sin destinatario de comisiones",
                            "Las suscripciones se rechazarán hasta que elijas quién cobra las comisiones.", fees_url, "Configurar"))
    pending = fees.pending_now(fund)
    if abs(pending - round4(last.comision_pendiente)) > Decimal("0.01") and not fund.fee_payments.filter(fecha__gt=last.fecha).exists():
        checks.append(Check("warn", f"{fund.name}: comisión pendiente",
                            f"La última valoración indica {last.comision_pendiente:.2f} € y el registro {pending:.2f} €. Vuelve a guardar la valoración.",
                            fees_url, "Ver comisiones"))
    if round4(last.valor_total) <= 0 and total > 0:
        checks.append(Check("error", f"{fund.name}: patrimonio a cero", "Hay participaciones pero el patrimonio es cero o negativo.", dash_url, "Revisar"))


PLACEHOLDER_RE = re.compile(r"^0+\d?$")


def _placeholder_doc(doc) -> bool:
    """Documentos de relleno como "000 000 000" o "000000001"."""
    return bool(PLACEHOLDER_RE.match(normalize_document_id(doc)))


def _check_accounts(checks):
    User = get_user_model()
    dup = (User.objects.exclude(email="").annotate(e=Lower("email")).values("e")
           .annotate(n=Count("id")).filter(n__gt=1))
    if dup:
        detail = "; ".join(
            f"{d['e']}: " + ", ".join(User.objects.filter(email__iexact=d["e"]).values_list("username", flat=True))
            for d in dup
        )
        checks.append(Check("warn", "Emails repetidos",
                            f"{detail}. Cada persona debe tener un email propio para iniciar sesión y recuperar la contraseña."))
    else:
        checks.append(Check("ok", "Emails únicos", "Ninguna cuenta comparte email."))

    investors = list(Investor.objects.select_related("user"))
    with_position = set(InvestorFund.objects.filter(participations__gt=0).values_list("investor_id", flat=True))
    empty = [i for i in investors if i.pk not in with_position and not i.user.is_staff]
    if empty:
        checks.append(Check("warn", "Fichas sin inversión",
                            "Sin participaciones: " + ", ".join(_name(i.user) for i in empty[:8]) +
                            ". Si son cuentas de prueba, elimínalas; si van a invertir, no hay nada que hacer.",
                            reverse("investors:investor_list"), "Ver inversores"))

    bad_docs = []
    for i in investors:
        if i.pk not in with_position:
            continue
        if not i.document_id:
            bad_docs.append(f"{_name(i.user)} (sin documento)")
        elif _placeholder_doc(i.document_id):
            bad_docs.append(f"{_name(i.user)} ({i.document_id}: parece de relleno)")
        elif document_id_error(normalize_document_id(i.document_id)):
            bad_docs.append(f"{_name(i.user)} ({i.document_id})")
    if bad_docs:
        checks.append(Check("warn", "Documentos de identidad pendientes",
                            ", ".join(bad_docs) + ". Necesarios para contratos, certificados e información fiscal.",
                            reverse("investors:investor_list"), "Ver inversores"))
    else:
        checks.append(Check("ok", "Documentos de identidad", "Todos los inversores con posición tienen un documento válido."))

    no_email = [i for i in investors if i.pk in with_position and not i.user.email]
    if no_email:
        checks.append(Check("warn", "Inversores sin email",
                            ", ".join(_name(i.user) for i in no_email[:8]) + ". No podrán recibir informes ni entrar a ver su inversión."))


def run_checks():
    today = timezone.localdate()
    checks = []
    _check_positions(checks)
    for fund in Fund.objects.order_by("id"):
        _check_fund(checks, fund, today)
    _check_accounts(checks)
    order = {"error": 0, "warn": 1, "ok": 2}
    checks.sort(key=lambda c: order[c.level])
    return checks


def summary(checks):
    return {
        "errors": sum(c.level == "error" for c in checks),
        "warnings": sum(c.level == "warn" for c in checks),
        "ok": sum(c.level == "ok" for c in checks),
    }
