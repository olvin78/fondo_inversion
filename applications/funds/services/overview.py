"""
Datos de las paginas de Fondos y Operaciones de cartera del panel del gestor.
"""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from applications.funds.models import Fund, FundPosition, FundTrade
from applications.investors.services.manager_dashboard import build_investor_overview
from core.utils.decimal import round4

ZERO = Decimal("0.0000")


# ---------------------------------------------------------------- Fondos

@dataclass
class FundCard:
    fund: Fund
    nav: Decimal
    nav_change_pct: Decimal | None
    capital_total: Decimal
    participations: Decimal
    active_investors: int
    last_valuation_date: date | None
    valuation_outdated: bool
    positions_count: int
    trades_count: int
    series: list = field(default_factory=list)


def fund_cards(viewer, today: date) -> list:
    funds = Fund.objects.select_related("risk_level").annotate(
        n_positions=Count("positions", filter=Q(positions__quantity__gt=0), distinct=True),
        n_trades=Count("trades", distinct=True),
    ).order_by("name")
    cards = []
    for fund in funds:
        o = build_investor_overview(fund, viewer, today)
        cards.append(FundCard(
            fund=fund,
            nav=o.nav,
            nav_change_pct=o.nav_change_pct,
            capital_total=o.capital_total,
            participations=o.total_participations,
            active_investors=o.active_investors,
            last_valuation_date=o.last_valuation_date,
            valuation_outdated=o.valuation_outdated,
            positions_count=fund.n_positions,
            trades_count=fund.n_trades,
            series=[p["capital"] for p in o.nav_series[-90:]],
        ))
    return cards


# ---------------------------------------------------- Operaciones de cartera

TRADE_TYPES = [("", "Todas"), ("BUY", "Compras"), ("SELL", "Ventas")]


@dataclass
class TradeFilters:
    q: str = ""
    type: str = ""
    fund: str = ""

    @property
    def active(self) -> bool:
        return any([self.q, self.type, self.fund])


def parse_trade_filters(params) -> TradeFilters:
    trade_type = params.get("type", "")
    fund = params.get("fund", "")
    return TradeFilters(
        q=params.get("q", "").strip()[:100],
        type=trade_type if trade_type in {"BUY", "SELL"} else "",
        fund=fund if fund.isdigit() else "",
    )


def trades_queryset(filters: TradeFilters):
    qs = FundTrade.objects.select_related(
        "fund", "product", "product__asset_class", "product__currency", "product__sector"
    ).order_by("-created_at", "-id")
    if filters.q:
        qs = qs.filter(
            Q(product__name__icontains=filters.q)
            | Q(product__ticker__icontains=filters.q)
            | Q(product__isin__icontains=filters.q)
        )
    if filters.type:
        qs = qs.filter(transaction_type=filters.type)
    if filters.fund:
        qs = qs.filter(fund_id=int(filters.fund))
    return qs


@dataclass
class TradeSummary:
    count: int = 0
    buys: Decimal = ZERO
    buys_count: int = 0
    sells: Decimal = ZERO
    sells_count: int = 0
    products: int = 0
    monthly: list = field(default_factory=list)

    @property
    def net_invested(self) -> Decimal:
        return round4(self.buys - self.sells)


def summarize_trades(qs) -> TradeSummary:
    """Totales y volumen mensual. El importe de una operacion es cantidad x precio."""
    rows = list(qs.values("transaction_type", "quantity", "price", "created_at"))
    summary = TradeSummary(count=len(rows), products=qs.values("product").distinct().count())
    monthly = {}
    tz = timezone.get_current_timezone()
    for r in rows:
        total = round4(r["quantity"] * r["price"])
        key = timezone.localtime(r["created_at"], tz).strftime("%Y-%m")
        bucket = monthly.setdefault(key, {"m": key, "buy": 0.0, "sell": 0.0})
        if r["transaction_type"] == "BUY":
            summary.buys += total
            summary.buys_count += 1
            bucket["buy"] += float(total)
        else:
            summary.sells += total
            summary.sells_count += 1
            bucket["sell"] += float(total)
    summary.buys = round4(summary.buys)
    summary.sells = round4(summary.sells)
    summary.monthly = [monthly[k] for k in sorted(monthly)]
    return summary


def current_positions(fund_id: str = "") -> list:
    """Cartera actual (a coste) para el resumen lateral."""
    qs = FundPosition.objects.filter(quantity__gt=0).select_related("product__currency", "fund")
    if fund_id:
        qs = qs.filter(fund_id=int(fund_id))
    positions = [
        {
            "name": p.product.name,
            "ticker": p.product.ticker or "",
            "currency": p.product.currency.symbol or p.product.currency.code,
            "cost": round4(p.quantity * p.avg_price),
            "quantity": p.quantity,
        }
        for p in qs
    ]
    total = sum((p["cost"] for p in positions), ZERO)
    for p in positions:
        p["weight"] = round4(p["cost"] / total * 100) if total else ZERO
    positions.sort(key=lambda p: p["cost"], reverse=True)
    return positions
