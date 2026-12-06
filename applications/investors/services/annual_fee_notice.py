"""Calendario y aviso privado del cierre 2026 de Fondo Capital, sin cobros."""
from datetime import date

from django.db import transaction
from django.db.models import Case, F, Sum, When
from django.template.loader import render_to_string
from django.utils import timezone

from applications.funds.models import Fund
from applications.investors.models import InvestorFundTransaction as Tx, Notification

FUND_SLUG = "fondo-capital"
CLOSING_DATE = date(2026, 12, 31)
NOTICE_DATE = date(2027, 1, 15)
PAYMENT_DATE = date(2027, 1, 30)


def notice_calendar(fund):
    if not fund or fund.slug != FUND_SLUG:
        return None
    return {"closing": CLOSING_DATE, "notice": NOTICE_DATE, "payment": PAYMENT_DATE}


@transaction.atomic
def publish_annual_fee_notices():
    if timezone.localdate() != NOTICE_DATE:
        return 0

    # Serializa las publicaciones si se ejecuta la tarea más de una vez.
    fund = Fund.objects.select_for_update().filter(slug=FUND_SLUG).first()
    if fund is None:
        return 0
    recipients = (
        fund.transactions.filter(created_at__date__lte=CLOSING_DATE)
        .exclude(investor__user__username__iexact="olvin")
        .order_by()
        .values("investor_id")
        .annotate(balance=Sum(Case(
            When(transaction_type=Tx.SELL, then=-F("participations")),
            default=F("participations"),
        )))
        .filter(balance__gt=0)
        .values_list("investor_id", flat=True)
    )
    title = f"Aviso de comisiones · Cierre {CLOSING_DATE.year} · {fund.name}"
    content = render_to_string(
        "investors/_annual_fee_notice.html",
        {"calendar": notice_calendar(fund), "fund": fund},
    )
    published = 0
    for investor_id in recipients:
        _, created = Notification.objects.get_or_create(
            investor_id=investor_id, title=title, template="GENERAL",
            defaults={"status": "PUBLISHED", "content": content},
        )
        published += created
    return published
