"""
Datos para las pantallas de orden del gestor (suscripcion y reembolso).

Prepara, en formato serializable, los inversores con sus posiciones por fondo
y los fondos con su valor de participacion vigente, para que la plantilla
solo tenga que mostrar y previsualizar la operacion.
"""
from dataclasses import dataclass
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from applications.funds.models import Fund, ValorDiarioFondo
from applications.investors.models import Investor, InvestorFund
from applications.funds.services import fees
from applications.investors.services.participations import buy_participations, sell_participations
from core.utils.decimal import round4

BUY = "buy"
SELL = "sell"


def _funds_data(today):
    data = []
    for fund in Fund.objects.order_by("name"):
        latest = fund.valores_diarios.order_by("-fecha").first()
        data.append({
            "id": fund.id,
            "name": fund.name,
            "currency": fund.currency or "EUR",
            "nav": float(round4(latest.nav)) if latest and latest.nav else 0.0,
            "valuation_date": latest.fecha.isoformat() if latest else None,
            "valuation_outdated": bool(latest is None or latest.fecha < today),
            "is_open": fund.is_open,
            "participations": float(round4(fund.total_participations)),
            "fee_rate": float(fees.entry_fee_rate(fund)),
            "fee_recipient": _user_label(fees.fee_recipient_user(fund)),
            "accrual": {k: float(v) for k, v in fees.accrual_inputs(fund).items()},
            "last_ib": float(round4(latest.capital_interactive_broker)) if latest else 0.0,
            "last_binance": float(round4(latest.capital_binance)) if latest else 0.0,
        })
    return data


def _investors_data(mode):
    positions = {}
    for pos in InvestorFund.objects.filter(participations__gt=0):
        positions.setdefault(pos.investor_id, {})[str(pos.fund_id)] = {
            "parts": float(round4(pos.participations)),
            "avg": float(round4(pos.average_price)),
        }

    qs = Investor.objects.select_related("user").order_by("user__first_name", "user__username")
    data = []
    for inv in qs:
        inv_positions = positions.get(inv.id, {})
        if mode == SELL and not inv_positions:
            continue  # solo se puede reembolsar a quien tiene posicion
        user = inv.user
        data.append({
            "id": inv.id,
            "name": user.get_full_name() or user.username,
            "email": user.email or "",
            "code": inv.client_code or "",
            "doc": inv.document_id or "",
            "manager": user.is_staff,
            "positions": inv_positions,
        })
    return data


def _user_label(user):
    return (user.get_full_name() or user.username) if user else None


def order_context(mode: str, selected_investor=None, selected_fund=None) -> dict:
    today = timezone.localdate()
    funds = _funds_data(today)
    investors = _investors_data(mode)
    # Comision de entrada del fondo preseleccionado (o del unico abierto).
    open_funds = list(Fund.objects.filter(is_open=True).select_related("fee_recipient"))
    fee_fund = next((f for f in open_funds if str(f.pk) == str(selected_fund)), open_funds[0] if open_funds else None)
    fee_rate = fees.entry_fee_rate(fee_fund) if fee_fund else Decimal("0")
    recipient = fees.fee_recipient_user(fee_fund) if fee_fund else None
    recipient_label = _user_label(recipient)
    return {
        "mode": mode,
        "funds_data": funds,
        "investors_data": investors,
        "order_config": {
            "mode": mode,
            "feeRate": float(fee_rate) if mode == BUY else 0.0,
            "feeRecipient": recipient_label if mode == BUY else None,
            "selectedInvestor": int(selected_investor) if str(selected_investor or "").isdigit() else None,
            "selectedFund": int(selected_fund) if str(selected_fund or "").isdigit() else None,
        },
        "fee_percent": round4(fee_rate * 100).normalize(),
        "fee_recipient_missing": mode == BUY and fee_fund is not None and recipient is None,
    }


# ---------------------------------------------------------------------------
# Ejecucion de ordenes con valoracion del dia
# ---------------------------------------------------------------------------

@dataclass
class TodayValuation:
    """Capital de los brokers que el gestor introduce al registrar la orden."""
    capital_ib: Decimal
    capital_binance: Decimal
    includes_order: bool  # el capital ya refleja el dinero de esta orden

    @property
    def total(self) -> Decimal:
        return round4(self.capital_ib + self.capital_binance)


def nav_before_order(fund, valuation: TodayValuation, *, mode, amount=None, participations=None) -> Decimal:
    """
    Valor de la participacion justo antes de la orden.

    Si el capital ya incluye la orden (dinero ya ingresado o ya retirado en el
    broker), se descuenta su efecto para que el precio sea el de antes:
      - suscripcion: (capital - importe) / participaciones
      - reembolso:   capital / (participaciones - participaciones vendidas)
    """
    total_parts = round4(fund.total_participations)
    if total_parts <= 0:
        raise ValidationError("El fondo no tiene participaciones: no se puede calcular el valor de la participación.")

    # Patrimonio neto = capital - comision de gestion pendiente (incluido el devengo de hoy).
    if not valuation.includes_order:
        nav = (valuation.total - fees.pending_after_today(fund, valuation.total)) / total_parts
    elif mode == BUY:
        before = valuation.total - amount
        nav = (before - fees.pending_after_today(fund, before)) / total_parts
    else:
        remaining = total_parts - participations
        if remaining <= 0:
            raise ValidationError("Con este reembolso el fondo se queda sin participaciones: indica el capital antes de la retirada.")
        nav = (valuation.total - fees.pending_after_today(fund, valuation.total)) / remaining

    nav = round4(nav)
    if nav <= 0:
        raise ValidationError("El capital indicado da un valor de participación igual o menor que cero. Revisa las cifras.")
    return nav


def _save_valuation(fund, valuation: TodayValuation, user):
    return ValorDiarioFondo.objects.update_or_create(
        fund=fund,
        fecha=timezone.localdate(),
        defaults={
            "capital_interactive_broker": valuation.capital_ib,
            "capital_binance": valuation.capital_binance,
            "creado_por": user,
        },
    )[0]


@transaction.atomic
def execute_order(*, mode, investor, fund, user, nav_price=None, valuation: TodayValuation | None = None,
                  amount=None, participations=None):
    """
    Registra una suscripcion o un reembolso. Con `valuation`, guarda tambien la
    valoracion del dia y usa su valor de participacion (ignora `nav_price`).
    Todo o nada: si algo falla no queda ni la valoracion ni la orden.
    Devuelve (transaccion, valor_de_participacion_usado).
    """
    if valuation is not None:
        nav_price = nav_before_order(fund, valuation, mode=mode, amount=amount, participations=participations)
        if not valuation.includes_order:
            # El dinero aun no esta en el broker: valoracion primero, orden despues.
            _save_valuation(fund, valuation, user)

    if mode == BUY:
        tx = buy_participations(investor=investor, fund=fund, amount=amount, nav_price=nav_price, executed_by=user.username, created_by=user)
    else:
        tx = sell_participations(investor=investor, fund=fund, participations=participations, nav_price=nav_price, executed_by=user.username, created_by=user)

    if valuation is not None and valuation.includes_order:
        # El capital ya refleja la orden: se guarda tras ella para que el
        # valor resultante coincida con el precio de la orden.
        _save_valuation(fund, valuation, user)
    return tx, nav_price
