"""Informe PDF del libro de movimientos, usando los mismos filtros que el panel."""
from django.template.loader import render_to_string
from django.utils import timezone

from applications.funds.models import Fund
from applications.investors.models import Investor
from applications.investors.services import movements


def build_movements_pdf(qs, filters):
    summary = movements.summarize(qs)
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
        "rows": movements.decorate(qs.iterator()),
        "filters": filters,
        "filter_investor": investor,
        "filter_fund": fund,
        "type_label": dict(movements.TYPE_CHOICES).get(filters.type, ""),
        "period_label": dict(movements.PERIOD_CHOICES).get(filters.period, ""),
        "generated_at": timezone.localtime(),
    })
    from weasyprint import HTML

    return HTML(string=html).write_pdf()
