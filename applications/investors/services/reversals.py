"""
Anulacion de movimientos (correccion de errores sin borrar nada).

Los movimientos son inmutables. Si uno es erroneo, se registra el movimiento
contrario enlazado (reversal_of), al mismo valor de participacion:
  - Suscripcion -> reembolso de las mismas participaciones; tambien se anula
    la comision de suscripcion que genero.
  - Reembolso   -> suscripcion de las mismas participaciones.
El historial conserva ambos movimientos y queda claro que se anularon.
"""
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from applications.funds.services import fees
from applications.investors.models import InvestorFund, InvestorFundTransaction as T
from core.utils.decimal import round4

FEE_MATCH_WINDOW = timedelta(seconds=30)


def is_reversed(tx) -> bool:
    return T.objects.filter(reversal_of=tx).exists()


def reversal_block_reason(tx) -> str | None:
    """Motivo por el que no se puede anular, o None si se puede."""
    if tx.reversal_of_id:
        return "Es una anulación: no se puede anular."
    if is_reversed(tx):
        return "Ya está anulado."
    if hasattr(tx, "fee_payment"):
        return "Es un cobro de comisión de gestión."
    if tx.transaction_type == T.BONUS:
        return "Los bonus no se anulan desde aquí."
    if _is_entry_fee(tx):
        return "Es una comisión de suscripción: anula la suscripción que la generó."
    return None


def _is_entry_fee(tx) -> bool:
    return fees.entry_fee_transactions(tx.fund).filter(pk=tx.pk).exists()


def _linked_entry_fee(tx):
    """Comision de suscripcion generada junto a esta suscripcion."""
    if tx.transaction_type != T.BUY:
        return None
    return fees.entry_fee_transactions(tx.fund).filter(
        reference__icontains=f"de la transacción de {tx.investor.user.username}",
        created_at__range=(tx.created_at - FEE_MATCH_WINDOW, tx.created_at + FEE_MATCH_WINDOW),
        reversal__isnull=True,
    ).order_by("created_at").first()


def _create_opposite(tx, *, user, reason):
    opposite = T.SELL if tx.transaction_type == T.BUY else T.BUY
    if opposite == T.SELL:
        position = InvestorFund.objects.select_for_update().get(investor=tx.investor, fund=tx.fund)
        if round4(position.participations) < round4(tx.participations):
            raise ValidationError(
                f"{tx.investor.user.get_full_name() or tx.investor.user.username} ya no tiene "
                f"{tx.participations:.4f} participaciones (tiene {position.participations:.4f}). "
                "Anula antes los reembolsos posteriores."
            )
    reverse = T.objects.create(
        investor=tx.investor, fund=tx.fund, transaction_type=opposite,
        participations=tx.participations, nav_price=tx.nav_price,
        reference=f"Anulación del movimiento #{tx.pk}",
        reversal_of=tx, note=reason[:255], created_by=user,
    )
    T.objects.filter(pk=reverse.pk).update(amount=tx.amount)
    return reverse


def _recompute_average_price(investor, fund):
    """Precio medio con las suscripciones vigentes (sin las anuladas ni las anulaciones)."""
    position = InvestorFund.objects.select_for_update().get(investor=investor, fund=fund)
    buys = T.objects.filter(
        investor=investor, fund=fund, transaction_type__in=[T.BUY, T.BONUS],
        reversal_of__isnull=True, reversal__isnull=True,
    )
    parts = sum((b.participations for b in buys), Decimal("0"))
    cost = sum((b.participations * b.nav_price for b in buys), Decimal("0"))
    position.average_price = round4(cost / parts) if parts else Decimal("0")
    position.save(update_fields=["average_price"])


@transaction.atomic
def reverse_transaction(tx, *, user, reason):
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Indica el motivo de la anulación.")
    tx = T.objects.select_for_update().select_related("investor__user", "fund").get(pk=tx.pk)
    blocked = reversal_block_reason(tx)
    if blocked:
        raise ValidationError(blocked)

    fee_tx = _linked_entry_fee(tx)
    reversals = [_create_opposite(tx, user=user, reason=reason)]
    if fee_tx is not None:
        reversals.append(_create_opposite(fee_tx, user=user, reason=f"Comisión de la suscripción #{tx.pk} anulada"))

    for r in reversals:
        _recompute_average_price(r.investor, r.fund)
    return reversals
