"""
Libro de movimientos de inversores para el panel del gestor.

Clasifica cada transaccion como suscripcion, reembolso o comision de gestion
(misma regla que la posicion del gestor) y calcula filtros, totales y la serie
mensual de flujos.
"""
import csv
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse
from django.utils import timezone

from applications.investors.models import InvestorFundTransaction
from applications.investors.services.manager_position import FEE, REDEMPTION, effect
from core.utils.decimal import round4

ZERO = Decimal("0.0000")
SUBSCRIPTION = "subscription"

TYPE_CHOICES = [
    ("", "Todos los tipos"),
    (SUBSCRIPTION, "Suscripciones"),
    (REDEMPTION, "Reembolsos"),
    (FEE, "Comisiones"),
]
TYPE_LABELS = {SUBSCRIPTION: "Suscripción", REDEMPTION: "Reembolso", FEE: "Comisión de gestión"}

PERIOD_CHOICES = [
    ("", "Todo el histórico"),
    ("month", "Este mes"),
    ("30d", "Últimos 30 días"),
    ("quarter", "Últimos 3 meses"),
    ("year", "Este año"),
]

_FEE_Q = (
    Q(transaction_type=InvestorFundTransaction.BONUS)
    | Q(reference__icontains="comisión")
    | Q(reference__icontains="comision")
    | Q(reference__icontains="honorario")
) & ~Q(reference__icontains="compra neta") & ~Q(transaction_type=InvestorFundTransaction.SELL)
_REDEMPTION_Q = Q(transaction_type=InvestorFundTransaction.SELL)
_SUBSCRIPTION_Q = ~_REDEMPTION_Q & ~_FEE_Q

TYPE_FILTERS = {SUBSCRIPTION: _SUBSCRIPTION_Q, REDEMPTION: _REDEMPTION_Q, FEE: _FEE_Q}


@dataclass
class MovementFilters:
    q: str = ""
    investor: str = ""
    type: str = ""
    fund: str = ""
    period: str = ""
    date_from: date | None = None
    date_to: date | None = None

    @property
    def active(self) -> bool:
        return any([self.q, self.investor, self.type, self.fund, self.period, self.date_from, self.date_to])


def _parse_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def parse_filters(params) -> MovementFilters:
    valid_types = {k for k, _ in TYPE_CHOICES}
    valid_periods = {k for k, _ in PERIOD_CHOICES}
    fund = params.get("fund", "")
    investor = params.get("investor", "")
    return MovementFilters(
        q=params.get("q", "").strip()[:100],
        investor=investor if investor.isdigit() else "",
        type=params.get("type", "") if params.get("type", "") in valid_types else "",
        fund=fund if fund.isdigit() else "",
        period=params.get("period", "") if params.get("period", "") in valid_periods else "",
        date_from=_parse_date(params.get("from")),
        date_to=_parse_date(params.get("to")),
    )


def _period_start(period: str, today: date) -> date | None:
    if period == "month":
        return today.replace(day=1)
    if period == "30d":
        return today - timedelta(days=30)
    if period == "quarter":
        return today - timedelta(days=91)
    if period == "year":
        return today.replace(month=1, day=1)
    return None


def filtered_queryset(filters: MovementFilters, today: date):
    qs = InvestorFundTransaction.objects.select_related("investor__user", "fund", "reversal_of").order_by("-created_at", "-id")
    if filters.q:
        q = filters.q
        qs = qs.filter(
            Q(investor__user__first_name__icontains=q)
            | Q(investor__user__last_name__icontains=q)
            | Q(investor__user__username__icontains=q)
            | Q(investor__user__email__icontains=q)
            | Q(investor__client_code__icontains=q)
            | Q(investor__document_id__icontains=q)
            | Q(reference__icontains=q)
        )
    if filters.investor:
        qs = qs.filter(investor_id=int(filters.investor))
    if filters.type:
        qs = qs.filter(TYPE_FILTERS[filters.type])
    if filters.fund:
        qs = qs.filter(fund_id=int(filters.fund))
    start = filters.date_from or _period_start(filters.period, today)
    if start:
        qs = qs.filter(created_at__date__gte=start)
    if filters.date_to:
        qs = qs.filter(created_at__date__lte=filters.date_to)
    return qs


@dataclass
class MovementSummary:
    count: int = 0
    subscriptions: Decimal = ZERO
    subscriptions_count: int = 0
    redemptions: Decimal = ZERO
    redemptions_count: int = 0
    fees: Decimal = ZERO
    fees_count: int = 0
    investors: int = 0
    monthly: list = field(default_factory=list)

    @property
    def net_flow(self) -> Decimal:
        """Dinero nuevo que entra al fondo: suscripciones + comisiones - reembolsos."""
        return round4(self.subscriptions + self.fees - self.redemptions)


def summarize(qs) -> MovementSummary:
    def agg(q):
        return qs.filter(q).aggregate(total=Sum("amount"), n=Count("id"))

    sub, red, fee = agg(_SUBSCRIPTION_Q), agg(_REDEMPTION_Q), agg(_FEE_Q)
    summary = MovementSummary(
        count=qs.count(),
        subscriptions=round4(sub["total"] or ZERO),
        subscriptions_count=sub["n"],
        redemptions=round4(red["total"] or ZERO),
        redemptions_count=red["n"],
        fees=round4(fee["total"] or ZERO),
        fees_count=fee["n"],
        investors=qs.values("investor").distinct().count(),
    )

    monthly = {}
    for kind, q in ((SUBSCRIPTION, _SUBSCRIPTION_Q), (REDEMPTION, _REDEMPTION_Q), (FEE, _FEE_Q)):
        rows = (
            qs.filter(q)
            .annotate(m=TruncMonth("created_at", tzinfo=timezone.get_current_timezone()))
            .values("m")
            .annotate(total=Sum("amount"))
            .order_by()
        )
        for row in rows:
            key = row["m"].strftime("%Y-%m")
            monthly.setdefault(key, {"m": key, SUBSCRIPTION: 0.0, REDEMPTION: 0.0, FEE: 0.0})[kind] = float(
                round4(row["total"] or ZERO)
            )
    summary.monthly = [monthly[k] for k in sorted(monthly)]
    return summary


@dataclass
class MovementRow:
    tx: InvestorFundTransaction
    kind: str
    label: str
    sign: int


def decorate(transactions) -> list:
    rows = []
    for tx in transactions:
        origin, s = effect(tx)
        kind = SUBSCRIPTION if origin == "own" else origin
        sign = (-1 if kind == REDEMPTION else 1) * s
        label = ("Anulación · " if tx.reversal_of_id else "") + TYPE_LABELS[kind]
        rows.append(MovementRow(tx=tx, kind=kind, label=label, sign=sign))
    return rows


def export_csv(qs) -> HttpResponse:
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    stamp = timezone.localdate().isoformat()
    response["Content-Disposition"] = f'attachment; filename="movimientos-{stamp}.csv"'
    response.write("﻿")
    writer = csv.writer(response, delimiter=";")
    writer.writerow(["Fecha", "Código", "Inversor", "Email", "Tipo", "Fondo", "Participaciones", "Valor participación", "Importe €", "Referencia"])
    for row in decorate(qs.iterator()):
        tx = row.tx
        user = tx.investor.user
        writer.writerow([
            timezone.localtime(tx.created_at).strftime("%d/%m/%Y %H:%M"),
            tx.investor.client_code or "",
            user.get_full_name() or user.username,
            user.email,
            row.label,
            tx.fund.name,
            f"{row.sign * tx.participations:.4f}".replace(".", ","),
            f"{tx.nav_price:.4f}".replace(".", ","),
            f"{row.sign * tx.amount:.2f}".replace(".", ","),
            tx.reference or "",
        ])
    return response
