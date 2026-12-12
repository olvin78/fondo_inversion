"""Informe PDF del libro de movimientos, usando los mismos filtros que el panel."""
from decimal import Decimal

from django.template.loader import render_to_string
from django.utils import timezone

from applications.funds.models import Fund, ValorDiarioFondo
from applications.investors.models import Investor
from applications.investors.services import movements


def valuation_insights(rows, filters, today):
    """Evolución por fondo con valoraciones publicadas dentro del periodo elegido."""
    fund_ids = {row.tx.fund_id for row in rows}
    if filters.fund:
        fund_ids.add(int(filters.fund))
    start = filters.date_from or movements._period_start(filters.period, today)
    valuations = ValorDiarioFondo.objects.filter(fund_id__in=fund_ids, nav__gt=0)
    if start:
        valuations = valuations.filter(fecha__gte=start)
    if filters.date_to:
        valuations = valuations.filter(fecha__lte=filters.date_to)
    by_fund = {}
    for valuation in valuations.order_by("fund_id", "fecha").select_related("fund"):
        by_fund.setdefault(valuation.fund_id, []).append(valuation)

    insights = []
    for items in by_fund.values():
        first, last = items[0], items[-1]
        minimum = min(items, key=lambda item: item.nav)
        maximum = max(items, key=lambda item: item.nav)
        peak = first.nav
        drawdown = Decimal("0")
        for item in items:
            peak = max(peak, item.nav)
            drawdown = max(drawdown, (peak - item.nav) / peak * 100)

        nav_range = maximum.nav - minimum.nav
        points = []
        total_days = max((last.fecha - first.fecha).days, 1)
        for item in items:
            x = Decimal("10") + Decimal("580") * (item.fecha - first.fecha).days / total_days
            y = Decimal("60") if not nav_range else Decimal("105") - (item.nav - minimum.nav) / nav_range * 90
            points.append(f"{x:.2f},{y:.2f}")
        insights.append({
            "fund": first.fund,
            "first": first,
            "last": last,
            "minimum": minimum,
            "maximum": maximum,
            "count": len(items),
            "change": last.nav - first.nav,
            "change_pct": (last.nav - first.nav) / first.nav * 100 if len(items) > 1 else None,
            "drawdown": drawdown,
            "points": " ".join(points),
            "end_point": points[-1],
        })
    return insights


def build_movements_pdf(qs, filters):
    summary = movements.summarize(qs)
    rows = movements.decorate(qs.iterator())
    maximum = max(
        (max(row["subscription"], row["redemption"], row["fee"]) for row in summary.monthly),
        default=0,
    )
    monthly = [
        {
            **row,
            "subscription_width": round(row["subscription"] / maximum * 100, 2) if maximum else 0,
            "redemption_width": round(row["redemption"] / maximum * 100, 2) if maximum else 0,
            "fee_width": round(row["fee"] / maximum * 100, 2) if maximum else 0,
        }
        for row in summary.monthly
    ]
    for row in monthly:
        row["net"] = row["subscription"] + row["fee"] - row["redemption"]
    net_max = max((abs(row["net"]) for row in monthly), default=0)
    for row in monthly:
        row["net_width"] = round(abs(row["net"]) / net_max * 100, 2) if net_max else 0

    activity = {}
    for row in rows:
        tx = row.tx
        user = tx.investor.user
        item = activity.setdefault(tx.investor_id, {
            "name": user.get_full_name() or user.username,
            "code": tx.investor.client_code or "",
            "count": 0,
            "total": Decimal("0"),
        })
        item["count"] += 1
        item["total"] += abs(tx.amount)
    ranking = sorted(activity.values(), key=lambda item: (-item["total"], item["name"]))[:5]
    largest = ranking[0]["total"] if ranking else Decimal("0")
    for item in ranking:
        item["width"] = round(item["total"] / largest * 100, 2) if largest else 0

    gross = summary.subscriptions + summary.redemptions + summary.fees
    distribution = [
        {"label": label, "amount": amount, "css": css,
         "width": round(amount / gross * 100, 2) if gross else 0}
        for label, amount, css in (
            ("Suscripciones", summary.subscriptions, "subscriptions"),
            ("Reembolsos", summary.redemptions, "redemptions"),
            ("Comisiones", summary.fees, "fees"),
        )
    ]
    offset = 0
    for item in distribution:
        item["offset"] = -offset
        offset += item["width"]
    investor = Investor.objects.select_related("user").filter(pk=filters.investor).first() if filters.investor else None
    fund = Fund.objects.filter(pk=filters.fund).first() if filters.fund else None
    html = render_to_string("investors/movements_pdf.html", {
        "summary": summary,
        "monthly": monthly,
        "distribution": distribution,
        "rows": rows,
        "ranking": ranking,
        "average_amount": gross / summary.count if summary.count else Decimal("0"),
        "first_date": min((row.tx.created_at for row in rows), default=None),
        "last_date": max((row.tx.created_at for row in rows), default=None),
        "valuations": valuation_insights(rows, filters, timezone.localdate()),
        "filters": filters,
        "filter_investor": investor,
        "filter_fund": fund,
        "type_label": dict(movements.TYPE_CHOICES).get(filters.type, ""),
        "period_label": dict(movements.PERIOD_CHOICES).get(filters.period, ""),
        "generated_at": timezone.localtime(),
    })
    from weasyprint import HTML

    return HTML(string=html).write_pdf()
