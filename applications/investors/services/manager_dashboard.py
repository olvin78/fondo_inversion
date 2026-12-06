"""
Datos del panel del gestor.

Toda la logica de calculo del panel vive aqui para mantener la vista
y la plantilla libres de reglas de negocio.

Las participaciones por inversor se calculan a partir de las transacciones
(BUY/BONUS suman, SELL resta), igual que Fund.total_participations, para que
las cifras del panel cuadren entre si.
"""
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from django.db.models import Case, DecimalField, F, Max, Q, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from applications.funds.models import Fund, FundDiversification, FundPosition, FundTrade
from applications.investors.models import Communication, Investor, InvestorFundTransaction
from core.utils.decimal import round4

ZERO = Decimal("0.0000")
DEC = DecimalField(max_digits=20, decimal_places=6)

INFLOW_TYPES = (InvestorFundTransaction.BUY, InvestorFundTransaction.BONUS)
OUTFLOW_TYPES = (InvestorFundTransaction.SELL,)


def _signed(field_name):
    """Suma con signo: entradas positivas, salidas negativas."""
    return Coalesce(
        Sum(
            Case(
                When(transaction_type__in=INFLOW_TYPES, then=F(field_name)),
                When(transaction_type__in=OUTFLOW_TYPES, then=-F(field_name)),
                default=Value(ZERO),
                output_field=DEC,
            )
        ),
        Value(ZERO, output_field=DEC),
    )


def _pct(part, total):
    if not total:
        return ZERO
    return round4(part / total * Decimal("100"))


@dataclass
class InvestorRow:
    investor: Investor
    participations: Decimal
    invested: Decimal
    value: Decimal
    pnl: Decimal | None
    pnl_pct: Decimal | None
    weight: Decimal
    can_impersonate: bool
    last_movement: datetime | None = None

    @property
    def profile_complete(self) -> bool:
        inv = self.investor
        return bool(inv.document_id and inv.phone and inv.user.email)


@dataclass
class ManagerDashboard:
    fund: Fund
    today: date
    nav: Decimal = ZERO
    nav_change_pct: Decimal | None = None
    capital_ibkr: Decimal = ZERO
    capital_binance: Decimal = ZERO
    capital_total: Decimal = ZERO      # patrimonio neto (brokers - comision de gestion pendiente)
    capital_gross: Decimal = ZERO      # capital en brokers
    fee_pending: Decimal = ZERO
    total_participations: Decimal = ZERO
    last_valuation_date: date | None = None
    valuation_outdated: bool = True
    days_since_valuation: int | None = None
    month_subscriptions: Decimal = ZERO
    month_redemptions: Decimal = ZERO
    investors: list = field(default_factory=list)
    active_investors: int = 0
    nav_series: list = field(default_factory=list)
    recent_movements: list = field(default_factory=list)
    recent_trades: list = field(default_factory=list)
    positions: list = field(default_factory=list)
    positions_total: Decimal = ZERO
    diversification: list = field(default_factory=list)
    investor_messages: list = field(default_factory=list)

    @property
    def month_net_flow(self) -> Decimal:
        return round4(self.month_subscriptions - self.month_redemptions)

    @property
    def ibkr_pct(self) -> Decimal:
        return _pct(self.capital_ibkr, self.capital_gross)

    @property
    def binance_pct(self) -> Decimal:
        return _pct(self.capital_binance, self.capital_gross)


def _valuation(dashboard: ManagerDashboard):
    fund = dashboard.fund
    valores = list(
        fund.valores_diarios.order_by("fecha").values(
            "fecha", "capital_interactive_broker", "capital_binance", "valor_total", "comision_pendiente", "nav"
        )
    )
    dashboard.nav_series = [
        {
            "d": v["fecha"].isoformat(),
            "nav": float(v["nav"] or 0),
            "capital": float(v["valor_total"] or 0),
        }
        for v in valores
    ]

    if not valores:
        return

    latest = valores[-1]
    dashboard.capital_ibkr = round4(latest["capital_interactive_broker"])
    dashboard.capital_binance = round4(latest["capital_binance"])
    dashboard.capital_gross = round4(dashboard.capital_ibkr + dashboard.capital_binance)
    dashboard.capital_total = round4(latest["valor_total"])
    dashboard.fee_pending = round4(latest["comision_pendiente"])
    dashboard.nav = round4(latest["nav"])
    dashboard.last_valuation_date = latest["fecha"]
    dashboard.days_since_valuation = (dashboard.today - latest["fecha"]).days
    dashboard.valuation_outdated = latest["fecha"] < dashboard.today

    if len(valores) > 1:
        previous_nav = valores[-2]["nav"]
        if previous_nav:
            dashboard.nav_change_pct = round4((latest["nav"] / previous_nav - 1) * Decimal("100"))


def _monthly_flows(dashboard: ManagerDashboard):
    month_start = dashboard.today.replace(day=1)
    flows = InvestorFundTransaction.objects.filter(
        fund=dashboard.fund, created_at__date__gte=month_start
    ).aggregate(
        subs=Coalesce(Sum("amount", filter=Q(transaction_type=InvestorFundTransaction.BUY)), Value(ZERO, output_field=DEC)),
        reds=Coalesce(Sum("amount", filter=Q(transaction_type=InvestorFundTransaction.SELL)), Value(ZERO, output_field=DEC)),
    )
    dashboard.month_subscriptions = round4(flows["subs"])
    dashboard.month_redemptions = round4(flows["reds"])


def _investor_rows(dashboard: ManagerDashboard, viewer):
    totals = {
        row["investor"]: row
        for row in InvestorFundTransaction.objects.filter(fund=dashboard.fund)
        .values("investor")
        .annotate(parts=_signed("participations"), invested=_signed("amount"), last=Max("created_at"))
    }

    rows = []
    for investor in Investor.objects.select_related("user").order_by("user__username"):
        data = totals.get(investor.id, {})
        parts = round4(data.get("parts", ZERO))
        invested = round4(data.get("invested", ZERO))
        value = round4(parts * dashboard.nav)
        # Sin valoracion valida no se puede calcular un resultado fiable.
        has_result = dashboard.nav > 0 and invested > 0
        pnl = round4(value - invested) if has_result else None
        rows.append(
            InvestorRow(
                investor=investor,
                participations=parts,
                invested=invested,
                value=value,
                pnl=pnl,
                pnl_pct=_pct(pnl, invested) if has_result else None,
                weight=_pct(parts, dashboard.total_participations),
                can_impersonate=_can_impersonate(viewer, investor.user),
                last_movement=data.get("last"),
            )
        )

    rows.sort(key=lambda r: (r.participations, r.investor.user.username), reverse=True)
    dashboard.investors = rows
    dashboard.active_investors = sum(1 for r in rows if r.participations > 0)


def _can_impersonate(viewer, target) -> bool:
    # Misma politica que core.hijack_permissions.can_hijack
    from core.hijack_permissions import can_hijack

    return target.pk != viewer.pk and can_hijack(viewer, target)


def _portfolio(dashboard: ManagerDashboard):
    positions = list(FundPosition.objects.filter(fund=dashboard.fund).select_related("product"))
    total = round4(sum((p.quantity * p.avg_price for p in positions), ZERO))
    dashboard.positions_total = total
    dashboard.positions = sorted(
        (
            {
                "product": p.product,
                "quantity": p.quantity,
                "avg_price": p.avg_price,
                "value": round4(p.quantity * p.avg_price),
                "weight": _pct(p.quantity * p.avg_price, total),
            }
            for p in positions
        ),
        key=lambda p: p["value"],
        reverse=True,
    )
    dashboard.diversification = list(
        FundDiversification.objects.filter(fund=dashboard.fund, is_active=True)
    )


def build_manager_dashboard(fund: Fund, viewer, today: date) -> ManagerDashboard:
    dashboard = ManagerDashboard(fund=fund, today=today)
    dashboard.total_participations = round4(fund.total_participations)

    _valuation(dashboard)
    _monthly_flows(dashboard)
    _investor_rows(dashboard, viewer)
    _portfolio(dashboard)

    dashboard.recent_movements = list(
        InvestorFundTransaction.objects.filter(fund=fund)
        .select_related("investor__user")
        .order_by("-created_at")[:8]
    )
    dashboard.recent_trades = list(
        FundTrade.objects.filter(fund=fund).select_related("product").order_by("-created_at")[:6]
    )
    dashboard.investor_messages = list(
        Communication.objects.filter(sender__is_staff=False)
        .select_related("sender", "investor__user")
        .order_by("-created_at")[:5]
    )
    return dashboard


def build_investor_overview(fund: Fund, viewer, today: date) -> ManagerDashboard:
    """Version ligera del panel: solo valoracion y filas de inversores."""
    dashboard = ManagerDashboard(fund=fund, today=today)
    dashboard.total_participations = round4(fund.total_participations)
    _valuation(dashboard)
    _investor_rows(dashboard, viewer)
    return dashboard


def investor_growth_series(fund: Fund, today: date) -> list:
    """
    Serie mensual: capital aportado acumulado (neto de reembolsos),
    patrimonio a cierre de mes e inversores con posicion.
    """
    txs = list(
        InvestorFundTransaction.objects.filter(fund=fund)
        .order_by("created_at")
        .values("investor_id", "transaction_type", "amount", "participations", "created_at")
    )
    if not txs:
        return []

    # Ultimo patrimonio conocido de cada mes
    month_capital = {}
    for v in fund.valores_diarios.order_by("fecha").values("fecha", "valor_total"):
        key = (v["fecha"].year, v["fecha"].month)
        month_capital[key] = v["valor_total"] or ZERO

    first = timezone.localtime(txs[0]["created_at"]).date()
    year, month = first.year, first.month
    contributed = ZERO
    parts_by_investor = {}
    idx = 0
    series = []
    while (year, month) <= (today.year, today.month):
        while idx < len(txs):
            tx = txs[idx]
            day = timezone.localtime(tx["created_at"]).date()
            if (day.year, day.month) > (year, month):
                break
            sign = -1 if tx["transaction_type"] in OUTFLOW_TYPES else 1
            contributed += sign * tx["amount"]
            parts_by_investor[tx["investor_id"]] = parts_by_investor.get(tx["investor_id"], ZERO) + sign * tx["participations"]
            idx += 1
        capital = month_capital.get((year, month))
        series.append({
            "m": f"{year:04d}-{month:02d}",
            "contributed": float(round4(contributed)),
            "capital": float(round4(capital)) if capital is not None else None,
            "investors": sum(1 for p in parts_by_investor.values() if p > 0),
        })
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return series


def fund_distribution(rows: list, top: int = 6) -> list:
    """Reparto del fondo por inversor: los mayores y el resto agrupado."""
    holders = [r for r in rows if r.participations > 0]
    holders.sort(key=lambda r: r.participations, reverse=True)
    data = [
        {
            "label": r.investor.user.get_full_name() or r.investor.user.username,
            "weight": float(r.weight),
            "value": float(r.value),
            "manager": r.investor.user.is_staff,
        }
        for r in holders[:top]
    ]
    rest = holders[top:]
    if rest:
        data.append({
            "label": f"Resto ({len(rest)})",
            "weight": float(sum((r.weight for r in rest), ZERO)),
            "value": float(sum((r.value for r in rest), ZERO)),
            "manager": False,
        })
    return data
