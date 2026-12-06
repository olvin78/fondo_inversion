"""
Comisiones del fondo (informacion privada del gestor).

Comision de suscripcion
    Porcentaje del importe aportado (Fund.entry_fee_rate). Se abona al
    destinatario (Fund.fee_recipient) en participaciones del fondo al mismo
    valor que la suscripcion. Ver investors/services/participations.py.

Comision de gestion (como un fondo real)
    Porcentaje anual sobre el patrimonio (Fund.management_fee_rate). No se
    quita a cada inversor: se devenga por dias en cada valoracion y se resta
    del patrimonio antes de calcular el valor de la participacion:

        devengo     = (capital - pendiente anterior) x tasa x dias / 365
        pendiente   = pendiente anterior + devengo - cobros
        patrimonio  = capital en brokers - pendiente
        valor part. = patrimonio / participaciones

    Da igual cada cuanto se valore: los dias sin valorar se devengan juntos en
    la siguiente valoracion. Cada inversor paga en proporcion a su parte y solo
    por los dias que ha estado.

    El gestor cobra lo pendiente cuando quiere (ManagementFeePayment): en
    dinero (lo retira del broker) o en participaciones (se reinvierte).
"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, DecimalField, F, Q, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from core.utils.decimal import round4

ZERO = Decimal("0.0000")
DAYS_PER_YEAR = Decimal("365")
_DEC = DecimalField(max_digits=20, decimal_places=6)


# ---------------------------------------------------------------------------
# Configuracion
# ---------------------------------------------------------------------------

def fee_recipient_user(fund):
    """Usuario que cobra las comisiones del fondo (o el configurado por defecto)."""
    if fund.fee_recipient_id:
        return fund.fee_recipient
    username = getattr(settings, "FUND_FEE_RECIPIENT", "")
    return get_user_model().objects.filter(username=username).first() if username else None


def entry_fee_rate(fund) -> Decimal:
    return Decimal(fund.entry_fee_rate if fund.entry_fee_rate is not None else settings.FUND_ENTRY_FEE_RATE)


# ---------------------------------------------------------------------------
# Participaciones y devengo
# ---------------------------------------------------------------------------

def participations_on(fund, fecha) -> Decimal:
    """Participaciones del fondo al cierre de `fecha` (hoy o futuro: las actuales)."""
    if fecha >= timezone.localdate():
        return round4(fund.total_participations)
    from applications.investors.models import InvestorFundTransaction as T

    total = fund.transactions.filter(created_at__date__lte=fecha).aggregate(
        total=Coalesce(Sum(Case(
            When(transaction_type__in=[T.BUY, T.BONUS], then=F("participations")),
            When(transaction_type=T.SELL, then=-F("participations")),
            default=Value(ZERO), output_field=_DEC,
        )), Value(ZERO, output_field=_DEC))
    )["total"]
    return round4(total)


def _paid(fund, *, until, inclusive=True) -> Decimal:
    lookup = {"fecha__lte" if inclusive else "fecha__lt": until}
    return fund.fee_payments.filter(**lookup).aggregate(
        t=Coalesce(Sum("amount"), Value(ZERO, output_field=_DEC)))["t"]


def accrual_for(valuation, fixed_accrual=None) -> tuple[Decimal, Decimal]:
    """
    (devengo de esta valoracion, comision pendiente tras ella).
    `valuation.valor_bruto` debe estar calculado. Con `fixed_accrual` se
    conserva el devengo ya calculado (al ajustar la valoracion por un cobro).
    """
    fund = valuation.fund
    earlier = fund.valores_diarios.filter(fecha__lt=valuation.fecha)
    if valuation.pk:
        earlier = earlier.exclude(pk=valuation.pk)
    accrued_before = earlier.aggregate(t=Coalesce(Sum("comision_devengada"), Value(ZERO, output_field=_DEC)))["t"]
    # Base del devengo: pendiente antes de este dia (sin los cobros de hoy,
    # para que cobrar no altere lo devengado).
    pending_before = round4(accrued_before - _paid(fund, until=valuation.fecha, inclusive=False))
    paid_today = round4(_paid(fund, until=valuation.fecha) - _paid(fund, until=valuation.fecha, inclusive=False))

    accrual = ZERO
    rate = Decimal(fund.management_fee_rate or 0)
    previous = earlier.order_by("-fecha").first()
    if rate > 0 and previous:
        start = previous.fecha
        if fund.management_fee_start and fund.management_fee_start > start:
            start = fund.management_fee_start
        days = (valuation.fecha - start).days
        base = valuation.valor_bruto - pending_before
        if days > 0 and base > 0:
            accrual = round4(base * rate * days / DAYS_PER_YEAR)
    if fixed_accrual is not None:
        accrual = round4(fixed_accrual)
    return accrual, max(round4(pending_before + accrual - paid_today), ZERO)


def recompute_from(fund, fecha):
    """
    Recalcula en orden las valoraciones desde `fecha` (devengo, pendiente y valor).
    Cada valoracion conserva sus participaciones: son una foto de ese momento.
    """
    for valuation in fund.valores_diarios.filter(fecha__gte=fecha).order_by("fecha"):
        valuation.save(keep_participations=True)


# ---------------------------------------------------------------------------
# Resumen para el panel
# ---------------------------------------------------------------------------

@dataclass
class FeeSummary:
    fund: object
    recipient: object
    entry_rate: Decimal
    management_rate: Decimal
    management_start: date | None
    last_valuation: object
    days_since_valuation: int | None
    pending: Decimal              # devengado y no cobrado a la ultima valoracion
    estimated_since: Decimal      # estimacion desde la ultima valoracion hasta hoy (aun no devengado)
    paid_year: Decimal
    entry_fees_year: Decimal
    accrued_year: Decimal

    @property
    def entry_percent(self):
        return round4(self.entry_rate * 100).normalize()

    @property
    def management_percent(self):
        return round4(self.management_rate * 100).normalize()

    @property
    def pending_total(self):
        return round4(self.pending + self.estimated_since)

    @property
    def recipient_name(self):
        return (self.recipient.get_full_name() or self.recipient.username) if self.recipient else None

    @property
    def stale(self):
        return self.days_since_valuation is None or self.days_since_valuation > 7


def pending_now(fund) -> Decimal:
    accrued = fund.valores_diarios.aggregate(t=Coalesce(Sum("comision_devengada"), Value(ZERO, output_field=_DEC)))["t"]
    paid = fund.fee_payments.aggregate(t=Coalesce(Sum("amount"), Value(ZERO, output_field=_DEC)))["t"]
    return max(round4(accrued - paid), ZERO)


def entry_fee_transactions(fund):
    """Movimientos con los que el destinatario ha cobrado comisiones de suscripcion."""
    return fund.transactions.filter(reference__icontains="de la transacción de").filter(
        Q(reference__istartswith="Comisión") | Q(reference__istartswith="Comision"))


def fee_summary(fund) -> FeeSummary:
    today = timezone.localdate()
    year_start = today.replace(month=1, day=1)
    last = fund.valores_diarios.order_by("-fecha").first()
    rate = Decimal(fund.management_fee_rate or 0)
    pending = pending_now(fund)

    estimated = ZERO
    days = (today - last.fecha).days if last else None
    if last and rate > 0 and days:
        start = max(last.fecha, fund.management_fee_start or last.fecha)
        accrual_days = (today - start).days
        if accrual_days > 0:
            estimated = round4(last.valor_total * rate * accrual_days / DAYS_PER_YEAR)

    sum_ = lambda qs, field: qs.aggregate(t=Coalesce(Sum(field), Value(ZERO, output_field=_DEC)))["t"]
    return FeeSummary(
        fund=fund,
        recipient=fee_recipient_user(fund),
        entry_rate=entry_fee_rate(fund),
        management_rate=rate,
        management_start=fund.management_fee_start,
        last_valuation=last,
        days_since_valuation=days,
        pending=pending,
        estimated_since=estimated,
        paid_year=round4(sum_(fund.fee_payments.filter(fecha__gte=year_start), "amount")),
        entry_fees_year=round4(sum_(entry_fee_transactions(fund).filter(created_at__date__gte=year_start), "amount")),
        accrued_year=round4(sum_(fund.valores_diarios.filter(fecha__gte=year_start), "comision_devengada")),
    )


# ---------------------------------------------------------------------------
# Cobro de la comision de gestion
# ---------------------------------------------------------------------------

@transaction.atomic
def collect_management_fee(*, fund, amount, method, user, note=""):
    """
    Registra el cobro de `amount` de la comision pendiente.
    En participaciones: el destinatario recibe amount / valor de la participacion.
    """
    from applications.funds.models import ManagementFeePayment, ValorDiarioFondo
    from applications.investors.models import Investor, InvestorFundTransaction

    # Bloquea el fondo para que dos cobros simultaneos no superen lo pendiente.
    type(fund).objects.select_for_update().get(pk=fund.pk)

    amount = round4(Decimal(amount))
    if amount <= 0:
        raise ValidationError("El importe a cobrar debe ser mayor que cero.")
    if method not in (ManagementFeePayment.CASH, ManagementFeePayment.UNITS):
        raise ValidationError("Forma de cobro no válida.")
    pending = pending_now(fund)
    if amount > pending:
        raise ValidationError(f"Solo hay {pending:.2f} € de comisión pendiente de cobro.")
    recipient = fee_recipient_user(fund)
    if not recipient:
        raise ValidationError("El fondo no tiene destinatario de comisiones. Configúralo en Comisiones.")

    today = timezone.localdate()
    last = ValorDiarioFondo.objects.filter(fund=fund).order_by("-fecha").first()
    if not last:
        raise ValidationError("El fondo no tiene valoraciones.")
    if last.fecha > today:
        raise ValidationError("Hay valoraciones con fecha futura: corrígelas antes de cobrar.")
    if method == ManagementFeePayment.CASH and last.fecha == today and amount > last.valor_bruto:
        raise ValidationError("El importe supera el capital registrado en los brókers.")

    tx = None
    if method == ManagementFeePayment.UNITS:
        nav = round4(last.nav)
        if nav <= 0:
            raise ValidationError("El valor de la participación no es válido.")
        investor, _ = Investor.objects.get_or_create(user=recipient)
        tx = InvestorFundTransaction.objects.create(
            investor=investor, fund=fund, transaction_type=InvestorFundTransaction.BUY,
            participations=round4(amount / nav), nav_price=nav,
            reference=f"Comisión de gestión cobrada en participaciones ({amount:.2f} €)",
            created_by=user,
        )
        InvestorFundTransaction.objects.filter(pk=tx.pk).update(amount=amount)

    payment = ManagementFeePayment.objects.create(
        fund=fund, fecha=today, amount=amount, method=method,
        recipient=recipient, transaction=tx, note=note[:255], created_by=user,
    )

    # Si ya hay valoracion de hoy, se ajusta para que refleje el cobro sin
    # cambiar el valor de la participacion:
    #  - en participaciones: se suman las nuevas participaciones del destinatario;
    #  - en dinero: el importe sale de los brokers (primero de Interactive Brokers).
    if last.fecha == today:
        if tx is not None:
            last.participaciones = round4(last.participaciones + tx.participations)
        else:
            from_ib = min(amount, last.capital_interactive_broker)
            last.capital_interactive_broker = round4(last.capital_interactive_broker - from_ib)
            last.capital_binance = round4(last.capital_binance - (amount - from_ib))
        last.save(keep_participations=True, keep_accrual=True)
    return payment


def accrual_inputs(fund) -> dict:
    """
    Datos para que la pantalla de ordenes calcule el devengo de una valoracion
    de hoy igual que accrual_for(): devengo = (capital - pendiente) x tasa x dias / 365.
    """
    today = timezone.localdate()
    earlier = fund.valores_diarios.filter(fecha__lt=today)
    accrued = earlier.aggregate(t=Coalesce(Sum("comision_devengada"), Value(ZERO, output_field=_DEC)))["t"]
    pending_before = round4(accrued - _paid(fund, until=today, inclusive=False))
    paid_today = round4(_paid(fund, until=today) - _paid(fund, until=today, inclusive=False))
    previous = earlier.order_by("-fecha").first()
    days = 0
    rate = Decimal(fund.management_fee_rate or 0)
    if previous and rate > 0:
        start = max(previous.fecha, fund.management_fee_start or previous.fecha)
        days = max((today - start).days, 0)
    return {"pending_before": pending_before, "paid_today": paid_today, "rate": rate, "days": days}


def pending_after_today(fund, gross) -> Decimal:
    """Comision pendiente que tendria una valoracion de hoy con capital `gross`."""
    data = accrual_inputs(fund)
    base = gross - data["pending_before"]
    accrual = round4(base * data["rate"] * data["days"] / DAYS_PER_YEAR) if base > 0 and data["days"] else ZERO
    return max(round4(data["pending_before"] + accrual - data["paid_today"]), ZERO)
