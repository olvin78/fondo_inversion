"""
Ficha del fondo (vista del gestor): metricas calculadas con las valoraciones reales.

Nada se inventa: si no hay datos suficientes, la metrica queda en None y la
plantilla muestra "—" con el motivo.

Rentabilidades sobre el valor de la participacion (NAV), que ya es neto de
comisiones: es la rentabilidad que obtiene un participe.
"""
import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from applications.funds.models import FundDiversification, FundPosition, FundTrade
from applications.funds.services import fees
from applications.investors.models import InvestorFund
from core.utils.decimal import round4

MIN_POINTS_RISK = 8  # observaciones minimas para volatilidad
MONTHS = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]


def _pct(now, base):
    if not base or now is None:
        return None
    return (float(now) / float(base) - 1) * 100


@dataclass
class Factsheet:
    fund: object
    today: date
    series: list = field(default_factory=list)       # [{"d": iso, "nav": float, "aum": float}]
    nav: Decimal | None = None
    nav_date: date | None = None
    first_nav: Decimal | None = None
    first_date: date | None = None
    change_last: float | None = None      # vs valoracion anterior
    ytd: float | None = None
    one_year: float | None = None
    since_inception: float | None = None
    annualized: float | None = None
    volatility: float | None = None
    max_drawdown: float | None = None
    max_drawdown_date: date | None = None
    aum: Decimal = Decimal("0")
    participations: Decimal = Decimal("0")
    investors: int = 0
    monthly: list = field(default_factory=list)       # [{"year": 2026, "months": [float|None x12], "total": float|None}]
    positions: list = field(default_factory=list)
    trades: list = field(default_factory=list)
    diversification: list = field(default_factory=list)
    fee: object = None

    @property
    def valuations(self):
        return len(self.series)

    @property
    def days_since_valuation(self):
        return (self.today - self.nav_date).days if self.nav_date else None


def _risk(fs: Factsheet, points):
    # Rentabilidades entre valoraciones consecutivas, anualizadas segun la separacion media.
    if len(points) < MIN_POINTS_RISK:
        return
    rets, gaps = [], []
    for (d0, n0), (d1, n1) in zip(points, points[1:]):
        if n0 > 0 and n1 > 0 and d1 > d0:
            rets.append(math.log(n1 / n0))
            gaps.append((d1 - d0).days)
    if len(rets) < MIN_POINTS_RISK - 1:
        return
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    periods_per_year = 365 / (sum(gaps) / len(gaps))
    fs.volatility = math.sqrt(var) * math.sqrt(periods_per_year) * 100


def _drawdown(fs: Factsheet, points):
    peak, worst, worst_date = None, 0.0, None
    for d, n in points:
        peak = n if peak is None or n > peak else peak
        dd = (n / peak - 1) * 100 if peak else 0
        if dd < worst:
            worst, worst_date = dd, d
    fs.max_drawdown, fs.max_drawdown_date = (worst, worst_date) if points else (None, None)


def _monthly(fs: Factsheet, points):
    """
    Rentabilidad de cada mes = NAV de cierre del mes / cierre del mes anterior.
    El primer mes se mide desde la primera valoracion; el total anual, desde el
    cierre del ano anterior (o desde la primera valoracion).
    """
    if not points:
        return
    closes, counts = {}, {}
    for d, n in points:
        closes[(d.year, d.month)] = n
        counts[(d.year, d.month)] = counts.get((d.year, d.month), 0) + 1
    keys = sorted(closes)
    by_year, prev = {}, points[0][1]
    for key in keys:
        # El mes de la primera valoracion, si solo tiene esa, no tiene variacion.
        inception_only = key == keys[0] and counts[key] == 1
        by_year.setdefault(key[0], [None] * 12)[key[1] - 1] = None if inception_only else (closes[key] / prev - 1) * 100
        prev = closes[key]
    rows = []
    for year in sorted(by_year, reverse=True):
        before = [k for k in keys if k[0] < year]
        start = closes[before[-1]] if before else points[0][1]
        end = closes[[k for k in keys if k[0] == year][-1]]
        rows.append({"year": year, "months": by_year[year], "total": (end / start - 1) * 100})
    fs.monthly = rows


def build_factsheet(fund, today: date | None = None) -> Factsheet:
    today = today or timezone.localdate()
    fs = Factsheet(fund=fund, today=today)
    vals = list(fund.valores_diarios.order_by("fecha").values("fecha", "nav", "valor_total"))
    fs.series = [{"d": v["fecha"].isoformat(), "nav": float(v["nav"]), "aum": float(v["valor_total"])} for v in vals]
    points = [(v["fecha"], float(v["nav"])) for v in vals if v["nav"]]

    if vals:
        last = vals[-1]
        fs.nav, fs.nav_date, fs.aum = round4(last["nav"]), last["fecha"], round4(last["valor_total"])
        fs.first_nav, fs.first_date = round4(vals[0]["nav"]), vals[0]["fecha"]
    if len(points) >= 2:
        fs.change_last = _pct(points[-1][1], points[-2][1])
        fs.since_inception = _pct(points[-1][1], points[0][1])
        # YTD: contra el ultimo cierre del ano anterior (o la primera valoracion del ano).
        jan1 = date(today.year, 1, 1)
        before = [n for d, n in points if d < jan1]
        base_ytd = before[-1] if before else next((n for d, n in points if d >= jan1), None)
        fs.ytd = _pct(points[-1][1], base_ytd) if base_ytd and points[0][0] <= today else None
        # 1 ano: solo si hay historia de al menos un ano.
        year_ago = today - timedelta(days=365)
        older = [n for d, n in points if d <= year_ago]
        fs.one_year = _pct(points[-1][1], older[-1]) if older else None
        days = (points[-1][0] - points[0][0]).days
        if days >= 365 and fs.since_inception is not None:
            fs.annualized = ((1 + fs.since_inception / 100) ** (365 / days) - 1) * 100
    if len(points) >= 2:  # con una sola valoracion no hay variacion que medir
        _risk(fs, points)
        _drawdown(fs, points)
        _monthly(fs, points)

    fs.participations = round4(fund.total_participations)
    fs.investors = InvestorFund.objects.filter(fund=fund, participations__gt=0).count()

    positions = list(FundPosition.objects.filter(fund=fund, quantity__gt=0).select_related(
        "product__asset_class", "product__country", "product__currency"))
    total_cost = sum((p.quantity * p.avg_price for p in positions), Decimal("0"))
    fs.positions = sorted(
        [{"position": p, "product": p.product, "cost": round4(p.quantity * p.avg_price),
          "weight": float(p.quantity * p.avg_price / total_cost * 100) if total_cost else 0.0} for p in positions],
        key=lambda r: r["cost"], reverse=True,
    )
    fs.trades = list(FundTrade.objects.filter(fund=fund).select_related("product").order_by("-created_at")[:8])
    fs.diversification = list(FundDiversification.objects.filter(fund=fund, is_active=True).order_by("order", "name"))
    fs.fee = fees.fee_summary(fund)
    return fs
