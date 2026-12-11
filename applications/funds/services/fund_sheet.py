"""Ficha del fondo en PDF, con el estilo de un informe bancario.

No calcula metricas propias de rentabilidad: reutiliza `factsheet.build_factsheet`
para el NAV, la rentabilidad y el historico. Lo que anade aqui es la parte
visual (graficos SVG) y la composicion por valor de mercado en euros.
"""
from __future__ import annotations

import math
from decimal import Decimal

from django.conf import settings
from django.template.loader import render_to_string
from django.utils import timezone

from applications.funds.models import Fund, FundPosition
from applications.funds.services import factsheet as metrics
from applications.products.models import ProductPrice

PALETTE = [
    "#0B1F3A", "#C5A059", "#A68646", "#64748B",
    "#1E293B", "#E5C992", "#94A3B8", "#7C6A45",
]

MESES = ["ene", "feb", "mar", "abr", "may", "jun",
         "jul", "ago", "sep", "oct", "nov", "dic"]


# ------------------------------------------------------------------
# Formato en espanol, sin depender del locale del servidor
# ------------------------------------------------------------------
def _dec(value) -> Decimal:
    if value is None:
        return Decimal("0")
    return value if isinstance(value, Decimal) else Decimal(str(value))


def num(value, decimals=2) -> str:
    text = f"{float(_dec(value)):,.{decimals}f}"
    return text.replace(",", "@").replace(".", ",").replace("@", ".")


def amount(value) -> str:
    return f"{num(value)} €"


def pct(value, decimals=2) -> str:
    if value is None:
        return "—"
    number = float(value)
    sign = "+" if number > 0 else ""
    return f"{sign}{num(number, decimals)} %"


def short_date(value) -> str:
    return f"{value.day:02d} {MESES[value.month - 1]} {value.year}"


# ------------------------------------------------------------------
# Divisas y precios
# ------------------------------------------------------------------
def eur_rate(currency_code) -> Decimal:
    code = (currency_code or "EUR").upper()
    if code == "USD":
        return Decimal("1") / Decimal(str(settings.FX_EURUSD))
    if code == "GBP":
        return Decimal("1") / Decimal(str(settings.FX_EURGBP))
    return Decimal("1")


def last_prices(product_ids):
    prices = {}
    for price in ProductPrice.objects.filter(product_id__in=product_ids).order_by("date"):
        prices[price.product_id] = price.price
    return prices


# ------------------------------------------------------------------
# Graficos SVG (WeasyPrint los dibuja directamente)
# ------------------------------------------------------------------
def nav_chart(series, width=530, height=200) -> str:
    if len(series) < 2:
        return ""

    left, right, top, bottom = 46, 12, 16, 34
    plot_w = width - left - right
    plot_h = height - top - bottom

    values = [value for _, value in series]
    lowest, highest = min(values), max(values)
    span = (highest - lowest) or (highest * 0.02) or 1
    lowest -= span * 0.18
    highest += span * 0.18
    span = highest - lowest

    first_day = series[0][0]
    total_days = (series[-1][0] - first_day).days or 1

    def x_at(day):
        return left + plot_w * ((day - first_day).days / total_days)

    def y_at(value):
        return top + plot_h * (1 - (value - lowest) / span)

    points = [(x_at(day), y_at(value)) for day, value in series]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    area = f"{left:.1f},{top + plot_h:.1f} {line} {points[-1][0]:.1f},{top + plot_h:.1f}"

    guides = []
    for step in range(4):
        value = lowest + span * (step / 3)
        y = y_at(value)
        guides.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" '
            f'stroke="#EAE6DC" stroke-width="0.7"/>'
            f'<text x="{left - 7}" y="{y + 3:.1f}" text-anchor="end" '
            f'font-size="7.2" fill="#94A3B8">{num(value, 2)}</text>'
        )

    labels = []
    for day, _ in (series[0], series[len(series) // 2], series[-1]):
        x = x_at(day)
        anchor = "start" if day == first_day else ("end" if day == series[-1][0] else "middle")
        labels.append(
            f'<text x="{x:.1f}" y="{height - 10}" text-anchor="{anchor}" '
            f'font-size="7.2" fill="#94A3B8">{day.day:02d} {MESES[day.month - 1]}</text>'
        )

    dots = "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="1.6" fill="#0B1F3A"/>'
        for x, y in points[:-1]
    )
    last_x, last_y = points[-1]

    return f"""
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" height="{height}">
  <defs>
    <linearGradient id="navArea" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#C5A059" stop-opacity="0.28"/>
      <stop offset="100%" stop-color="#C5A059" stop-opacity="0.02"/>
    </linearGradient>
  </defs>
  {''.join(guides)}
  <polygon points="{area}" fill="url(#navArea)"/>
  <polyline points="{line}" fill="none" stroke="#0B1F3A" stroke-width="1.6"
            stroke-linejoin="round" stroke-linecap="round"/>
  {dots}
  <circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="3" fill="#C5A059" stroke="#fff" stroke-width="1.2"/>
  {''.join(labels)}
</svg>"""


def donut_chart(items, size=128) -> str:
    total = sum(item["value"] for item in items)
    if not total:
        return ""

    center = size / 2
    outer, inner = size / 2 - 2, size / 2 - 24

    if len(items) == 1:
        item = items[0]
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
            f'width="{size}" height="{size}"><circle cx="{center}" cy="{center}" '
            f'r="{(outer + inner) / 2}" fill="none" stroke="{item["color"]}" '
            f'stroke-width="{outer - inner}"/></svg>'
        )

    paths = []
    angle = -math.pi / 2
    for item in items:
        sweep = 2 * math.pi * (item["value"] / total)
        end = angle + sweep
        large = 1 if sweep > math.pi else 0
        x1o, y1o = center + outer * math.cos(angle), center + outer * math.sin(angle)
        x2o, y2o = center + outer * math.cos(end), center + outer * math.sin(end)
        x1i, y1i = center + inner * math.cos(angle), center + inner * math.sin(angle)
        x2i, y2i = center + inner * math.cos(end), center + inner * math.sin(end)
        paths.append(
            f'<path d="M {x1o:.2f} {y1o:.2f} A {outer:.2f} {outer:.2f} 0 {large} 1 '
            f'{x2o:.2f} {y2o:.2f} L {x2i:.2f} {y2i:.2f} A {inner:.2f} {inner:.2f} 0 '
            f'{large} 0 {x1i:.2f} {y1i:.2f} Z" fill="{item["color"]}"/>'
        )
        angle = end

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'width="{size}" height="{size}">{"".join(paths)}</svg>'
    )


# ------------------------------------------------------------------
# Composicion por valor de mercado
# ------------------------------------------------------------------
def _market_holdings(fund):
    positions = list(
        FundPosition.objects.filter(fund=fund, quantity__gt=0).select_related(
            "product", "product__asset_class", "product__country", "product__currency",
        )
    )
    prices = last_prices([p.product_id for p in positions])
    holdings, invested = [], Decimal("0")

    for position in positions:
        product = position.product
        price = prices.get(product.id) or position.avg_price
        rate = eur_rate(product.currency.code if product.currency_id else "EUR")
        value = _dec(position.quantity) * _dec(price) * rate
        cost = _dec(position.quantity) * _dec(position.avg_price) * rate
        invested += value
        holdings.append({
            "name": product.name,
            "ticker": product.ticker or "—",
            "isin": product.isin or "",
            "asset_class": product.asset_class.name if product.asset_class_id else "Sin clase",
            "country": product.country.name if product.country_id else "—",
            "currency": product.currency.code if product.currency_id else "EUR",
            "value": value,
            "gain": value - cost,
            "gain_pct": ((value - cost) / cost * 100) if cost else Decimal("0"),
        })

    holdings.sort(key=lambda item: item["value"], reverse=True)
    return holdings, invested


def _group(holdings, key, patrimony, extra=()):
    buckets = {}
    for holding in holdings:
        buckets.setdefault(holding[key], Decimal("0"))
        buckets[holding[key]] += holding["value"]
    for label, value in extra:
        buckets.setdefault(label, Decimal("0"))
        buckets[label] += value

    items = sorted(buckets.items(), key=lambda pair: pair[1], reverse=True)
    return [
        {
            "label": label,
            "value": float(value),
            "pct": (float(value) / float(patrimony) * 100) if patrimony else 0.0,
            "pct_text": num((float(value) / float(patrimony) * 100) if patrimony else 0, 1) + " %",
            "amount_text": amount(value),
            "color": PALETTE[index % len(PALETTE)],
        }
        for index, (label, value) in enumerate(items)
    ]


def _period_rows(fs):
    """Rentabilidades de referencia, solo con datos reales disponibles."""
    rows = [
        {"label": "Última valoración", "value": fs.change_last},
        {"label": "Año en curso", "value": fs.ytd},
        {"label": "Últimos 12 meses", "value": fs.one_year},
        {"label": "Desde el inicio", "value": fs.since_inception},
        {"label": "Anualizada", "value": fs.annualized},
    ]
    for row in rows:
        row["text"] = pct(row["value"])
        row["positive"] = bool(row["value"] is not None and row["value"] >= 0)
    return rows


def _monthly_rows(fund):
    """Valor liquidativo y variacion de cada mes con datos."""
    closes = {}
    for valuation in fund.valores_diarios.order_by("fecha"):
        if valuation.nav:
            closes[(valuation.fecha.year, valuation.fecha.month)] = (valuation.fecha, valuation.nav)

    keys = sorted(closes)
    rows = []
    for previous_key, key in zip(keys, keys[1:]):
        day, nav = closes[key]
        _, base = closes[previous_key]
        if not base:
            continue
        change = (float(nav) / float(base) - 1) * 100
        rows.append({
            "label": f"{MESES[day.month - 1]} {day.year}",
            "nav": num(nav, 4),
            "text": pct(change),
            "positive": change >= 0,
        })
    return rows


def build_sheet_context(fund: Fund):
    fs = metrics.build_factsheet(fund)
    holdings, invested = _market_holdings(fund)

    patrimony = _dec(fs.aum) if fs.aum else invested
    cash = patrimony - invested
    if cash < 0:
        cash = Decimal("0")

    for holding in holdings:
        holding["weight"] = (holding["value"] / patrimony * 100) if patrimony else Decimal("0")
        holding["weight_text"] = num(holding["weight"], 1) + " %"
        holding["value_text"] = amount(holding["value"])

    series = [(valuation.fecha, float(valuation.nav)) for valuation in fund.valores_diarios.order_by("fecha") if valuation.nav]
    by_class = _group(holdings, "asset_class", patrimony)
    by_country = _group(holdings, "country", patrimony)
    by_currency = _group(holdings, "currency", patrimony, extra=(("Efectivo", cash),))

    risk_level = None
    if fund.risk_level_id:
        risk_level = max(1, min(7, fund.risk_level.level))

    return {
        "fund": fund,
        "fs": fs,
        "nav_text": num(fs.nav, 4) if fs.nav is not None else "—",
        "nav_date": short_date(fs.nav_date) if fs.nav_date else "—",
        "inception_date": short_date(fs.first_date) if fs.first_date else "—",
        "patrimony_text": amount(patrimony),
        "invested_text": amount(invested),
        "cash_text": amount(cash),
        "cash_pct_text": num((float(cash) / float(patrimony) * 100) if patrimony else 0, 1) + " %",
        "cash_pct": (float(cash) / float(patrimony) * 100) if patrimony else 0,
        "participations_text": num(fs.participations, 4),
        "investors": fs.investors,
        "total_return": fs.since_inception,
        "total_return_text": pct(fs.since_inception),
        "total_return_positive": bool(fs.since_inception is not None and fs.since_inception >= 0),
        "period_rows": _period_rows(fs),
        "monthly": _monthly_rows(fund),
        "best_nav": num(max((value for _, value in series), default=0), 4) if series else "—",
        "worst_nav": num(min((value for _, value in series), default=0), 4) if series else "—",
        "holdings": holdings,
        "top_holdings": holdings[:10],
        "rest_count": max(0, len(holdings) - 10),
        "by_class": by_class,
        "by_country": by_country,
        "by_currency": by_currency,
        "chart": nav_chart(series),
        "donut": donut_chart(by_class),
        "risk_level": risk_level,
        "risk_scale": range(1, 8),
        "volatility_text": num(fs.volatility, 1) + " %" if fs.volatility is not None else "—",
        "drawdown_text": pct(fs.max_drawdown, 1) if fs.max_drawdown is not None else "—",
        "management_fee_text": num(_dec(fund.management_fee_rate) * 100, 2) + " %",
        "entry_fee_text": num(_dec(fund.entry_fee_rate) * 100, 2) + " %",
        "generated_at": timezone.localtime(),
        "year": timezone.localdate().year,
    }


def sheet_filename(fund: Fund):
    return f"Ficha-{fund.slug or 'fondo'}-{timezone.localdate():%Y%m}.pdf"


def build_fund_sheet_pdf(fund: Fund):
    fs = metrics.build_factsheet(fund)
    valuations = list(fund.valores_diarios.order_by("fecha"))
    series = [(v.fecha, float(v.nav)) for v in valuations if v.nav]
    html = render_to_string("funds/factsheet_pdf.html", {
        "fund": fund,
        "fs": fs,
        "chart": nav_chart(series),
        "valuations": list(reversed(valuations)),
        "generated_at": timezone.localtime(),
    })
    from weasyprint import HTML

    return HTML(string=html).write_pdf()
