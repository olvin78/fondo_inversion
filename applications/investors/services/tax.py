"""
Informacion fiscal anual de un inversor (orientativa).

En Espana, al reembolsar participaciones de un fondo se genera una ganancia o
perdida patrimonial = valor de transmision - valor de adquisicion, y las
participaciones vendidas son las mas antiguas (FIFO). El valor de adquisicion
incluye los gastos de la compra: la comision de suscripcion.

Se calcula a partir de los movimientos (inmutables) del inversor:
  BUY / BONUS -> lote (participaciones, coste)
  SELL        -> consume lotes en orden de entrada
"""
from collections import deque
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from applications.funds.models import Fund
from applications.funds.services import fees
from applications.investors.models import InvestorFundTransaction as T
from django.utils import timezone

from core.utils.decimal import round4

ZERO = Decimal("0")
FEE_MATCH_WINDOW = timedelta(seconds=30)


@dataclass
class Lot:
    date: date
    participations: Decimal
    cost: Decimal  # coste total del lote (incluida la comision de suscripcion)

    @property
    def unit_cost(self):
        return self.cost / self.participations if self.participations else ZERO


@dataclass
class SaleLine:
    date: date
    fund: Fund
    participations: Decimal
    proceeds: Decimal
    cost: Decimal
    first_purchase: date | None
    # Lotes consumidos: (fecha de compra, participaciones, coste)
    lots: list = field(default_factory=list)

    @property
    def gain(self):
        return round4(self.proceeds - self.cost)


@dataclass
class YearEndPosition:
    fund: Fund
    participations: Decimal
    nav: Decimal | None
    nav_date: date | None
    cost: Decimal

    @property
    def value(self):
        return round4(self.participations * self.nav) if self.nav is not None else None

    @property
    def unrealized(self):
        return round4(self.value - self.cost) if self.value is not None else None


@dataclass
class TaxReport:
    investor: object
    year: int
    sales: list
    positions: list
    subscriptions: Decimal
    entry_fees: Decimal
    years_available: list

    @property
    def gains(self):
        return round4(sum((s.gain for s in self.sales if s.gain > 0), ZERO))

    @property
    def losses(self):
        return round4(sum((s.gain for s in self.sales if s.gain < 0), ZERO))

    @property
    def net(self):
        return round4(self.gains + self.losses)

    @property
    def proceeds(self):
        return round4(sum((s.proceeds for s in self.sales), ZERO))

    @property
    def year_end_value(self):
        return round4(sum((p.value or ZERO for p in self.positions), ZERO))


def _entry_fee_for(tx, username) -> Decimal:
    """Comision de suscripcion pagada en esta compra (movimiento del destinatario)."""
    fee_tx = fees.entry_fee_transactions(tx.fund).filter(reversal__isnull=True).filter(
        reference__icontains=f"de la transacción de {username}",
        created_at__range=(tx.created_at - FEE_MATCH_WINDOW, tx.created_at + FEE_MATCH_WINDOW),
    ).order_by("created_at").first()
    return round4(fee_tx.amount) if fee_tx else ZERO


def build_tax_report(investor, year: int) -> TaxReport:
    username = investor.user.username
    # Los movimientos anulados y sus anulaciones se compensan: no cuentan.
    txs = list(
        T.objects.filter(investor=investor, reversal_of__isnull=True, reversal__isnull=True)
        .select_related("fund").order_by("created_at", "id")
    )
    years = sorted({timezone.localtime(t.created_at).year for t in txs} | {timezone.localdate().year}, reverse=True)

    lots_by_fund: dict[int, deque] = {}
    sales, subscriptions, entry_fees = [], ZERO, ZERO
    end = date(year, 12, 31)

    for tx in txs:
        tx_date = timezone.localtime(tx.created_at).date()
        if tx_date > end:
            break
        lots = lots_by_fund.setdefault(tx.fund_id, deque())
        if tx.transaction_type in (T.BUY, T.BONUS):
            fee = _entry_fee_for(tx, username) if tx.transaction_type == T.BUY else ZERO
            cost = round4(tx.amount + fee)
            lots.append(Lot(tx_date, round4(tx.participations), cost))
            if tx_date.year == year and tx.transaction_type == T.BUY:
                subscriptions += cost
                entry_fees += fee
        elif tx.transaction_type == T.SELL:
            remaining, cost, used = round4(tx.participations), ZERO, []
            while remaining > 0 and lots:
                lot = lots[0]
                take = min(remaining, lot.participations)
                part_cost = round4(lot.unit_cost * take)
                used.append((lot.date, take, part_cost))
                cost += part_cost
                lot.cost = round4(lot.cost - part_cost)
                lot.participations = round4(lot.participations - take)
                remaining = round4(remaining - take)
                if lot.participations <= 0:
                    lots.popleft()
            if tx_date.year == year:
                sales.append(SaleLine(
                    date=tx_date, fund=tx.fund, participations=round4(tx.participations),
                    proceeds=round4(tx.amount), cost=round4(cost),
                    first_purchase=used[0][0] if used else None, lots=used,
                ))

    positions = []
    for fund_id, lots in lots_by_fund.items():
        parts = round4(sum((l.participations for l in lots), ZERO))
        if parts <= 0:
            continue
        fund = Fund.objects.get(pk=fund_id)
        valuation = fund.valores_diarios.filter(fecha__lte=end).order_by("-fecha").first()
        positions.append(YearEndPosition(
            fund=fund, participations=parts,
            nav=round4(valuation.nav) if valuation else None,
            nav_date=valuation.fecha if valuation else None,
            cost=round4(sum((l.cost for l in lots), ZERO)),
        ))

    return TaxReport(
        investor=investor, year=year, sales=sales, positions=positions,
        subscriptions=round4(subscriptions), entry_fees=round4(entry_fees), years_available=years,
    )
