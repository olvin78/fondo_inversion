from decimal import Decimal
from core.utils.decimal import round4
from django.core.exceptions import ValidationError
from django.db import transaction
from applications.funds.services import fees
from applications.investors.models import (
    Investor,
    InvestorFund,
    InvestorFundTransaction,
)

BUY = "BUY"
SELL = "SELL"


def get_fee_recipient(fund):
    """
    Perfil de inversor que recibe las comisiones del fondo (Fund.fee_recipient).
    Falla de forma explicita si no hay destinatario, para no perder comisiones en silencio.
    """
    user = fees.fee_recipient_user(fund)
    if user is None:
        raise ValidationError(
            f"El fondo {fund.name} no tiene destinatario de comisiones. Elígelo en Comisiones."
        )
    recipient, _ = Investor.objects.get_or_create(user=user)
    return recipient


@transaction.atomic
def buy_participations(*, investor, fund, amount, nav_price, executed_by=None, created_by=None):
    """
    Compra de participaciones (importe bruto en €).
    Se descuenta la comision de entrada, que se abona al gestor en participaciones.
    """
    amount = round4(Decimal(amount))
    nav_price = round4(Decimal(nav_price))
    if amount <= 0 or nav_price <= 0:
        raise ValidationError("El importe y el valor de la participación deben ser mayores que cero.")

    fee_rate = fees.entry_fee_rate(fund)
    fee_percent = round4(fee_rate * 100).normalize()
    net_percent = round4(100 - fee_rate * 100).normalize()
    fee_recipient = get_fee_recipient(fund)

    fee_amount = round4(amount * fee_rate)
    net_investor_amount = round4(amount - fee_amount)
    investor_participations = round4(net_investor_amount / nav_price)

    # Transaccion del inversor (neto)
    tx = InvestorFundTransaction.objects.create(
        investor=investor,
        fund=fund,
        transaction_type=BUY,
        participations=investor_participations,
        nav_price=nav_price,
        amount=net_investor_amount,
        reference=f"Compra neta ({net_percent}%) - Comisión {fee_percent}% descontada. Gestor: {executed_by}" if executed_by else "",
        created_by=created_by,
    )
    InvestorFundTransaction.objects.filter(id=tx.id).update(amount=net_investor_amount)

    # Comision de entrada abonada al gestor en participaciones del mismo fondo
    if fee_amount > 0:
        commission_tx = InvestorFundTransaction.objects.create(
            investor=fee_recipient,
            fund=fund,
            transaction_type=BUY,
            participations=round4(fee_amount / nav_price),
            nav_price=nav_price,
            amount=fee_amount,
            reference=f"Comisión {fee_percent}% de la transacción de {investor.user.username}",
            created_by=created_by,
        )
        InvestorFundTransaction.objects.filter(id=commission_tx.id).update(amount=fee_amount)

    return tx


@transaction.atomic
def sell_participations(*, investor, fund, participations, nav_price, executed_by=None, created_by=None):
    """
    Venta de participaciones
    """
    participations = round4(Decimal(participations))
    nav_price = round4(Decimal(nav_price))

    position = InvestorFund.objects.select_for_update().get(
        investor=investor,
        fund=fund,
    )

    if participations > position.participations:
        raise ValueError("No se pueden vender más participaciones de las que se tienen")

    amount = round4(participations * nav_price)

    tx = InvestorFundTransaction.objects.create(
        investor=investor,
        fund=fund,
        transaction_type=SELL,
        participations=participations,
        nav_price=nav_price,
        amount=amount,
        reference=f"Venta ejecutada por {executed_by}" if executed_by else "",
        created_by=created_by,
    )

    return tx
