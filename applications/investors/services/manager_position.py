"""
Posicion personal del gestor como inversor del fondo.

El gestor tiene dos origenes de participaciones:
- Aportaciones propias (compras de su propio capital).
- Comisiones de gestion, que se le abonan en participaciones.

Este servicio los separa para que el gestor vea su inversion real
y lo que ha cobrado por gestionar.
"""
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from django.utils import timezone

from applications.funds.models import Fund
from applications.investors.models import Investor, InvestorFundTransaction
from core.utils.decimal import round4

ZERO = Decimal("0.0000")

OWN = "own"
FEE = "fee"
REDEMPTION = "redemption"

ORIGIN_LABELS = {
    OWN: "Aportación propia",
    FEE: "Comisión de gestión",
    REDEMPTION: "Reembolso",
}

FEE_MARKERS = ("comisión", "comision", "honorario")


def effect(tx: InvestorFundTransaction) -> tuple[str, int]:
    """
    (origen, signo) del movimiento. Una anulacion deshace el origen del
    movimiento que anula: anular una comision resta comisiones, no suma reembolsos.
    """
    if tx.reversal_of_id:
        return classify(tx.reversal_of), -1
    return classify(tx), 1


def classify(tx: InvestorFundTransaction) -> str:
    if tx.transaction_type == InvestorFundTransaction.SELL:
        return REDEMPTION
    reference = (tx.reference or "").lower()
    if tx.transaction_type == InvestorFundTransaction.BONUS or any(m in reference for m in FEE_MARKERS):
        # Las compras de otros inversores llevan "Comisión 1% descontada" en su
        # referencia, pero esas pertenecen al inversor, no al gestor.
        if "compra neta" in reference:
            return OWN
        return FEE
    return OWN


@dataclass
class MovementRow:
    tx: InvestorFundTransaction
    origin: str
    label: str
    sign: int


@dataclass
class ManagerPosition:
    fund: Fund
    investor: Investor
    nav: Decimal = ZERO
    total_participations: Decimal = ZERO
    fund_participations: Decimal = ZERO
    own_participations: Decimal = ZERO
    fee_participations: Decimal = ZERO
    redeemed_participations: Decimal = ZERO
    own_contributed: Decimal = ZERO
    fees_earned: Decimal = ZERO
    redeemed_amount: Decimal = ZERO
    movements: list = field(default_factory=list)
    series: list = field(default_factory=list)

    @property
    def value(self) -> Decimal:
        return round4(self.total_participations * self.nav)

    @property
    def fund_weight(self) -> Decimal:
        if not self.fund_participations:
            return ZERO
        return round4(self.total_participations / self.fund_participations * Decimal("100"))

    @property
    def own_value(self) -> Decimal:
        return round4(self.own_participations * self.nav)

    @property
    def fee_value(self) -> Decimal:
        return round4(self.fee_participations * self.nav)

    @property
    def net_contributed(self) -> Decimal:
        """Capital propio aportado menos lo reembolsado."""
        return round4(self.own_contributed - self.redeemed_amount)

    @property
    def result(self) -> Decimal | None:
        """Resultado sobre el capital propio (las comisiones cuentan como ganancia)."""
        if self.nav <= 0:
            return None
        return round4(self.value - self.net_contributed)

    @property
    def result_pct(self) -> Decimal | None:
        if self.result is None or self.net_contributed <= 0:
            return None
        return round4(self.result / self.net_contributed * Decimal("100"))

    @property
    def fee_share_pct(self) -> Decimal:
        gross = self.own_participations + self.fee_participations
        if not gross:
            return ZERO
        return round4(self.fee_participations / gross * Decimal("100"))


def build_manager_position(fund: Fund, investor: Investor) -> ManagerPosition:
    position = ManagerPosition(fund=fund, investor=investor)
    position.fund_participations = round4(fund.total_participations)

    valores = list(fund.valores_diarios.order_by("fecha").values_list("fecha", "nav"))
    if valores:
        position.nav = round4(valores[-1][1])

    txs = list(
        InvestorFundTransaction.objects.filter(investor=investor, fund=fund)
        .select_related("reversal_of", "reversal").order_by("created_at")
    )

    parts_by_day = defaultdict(lambda: ZERO)
    contributed_by_day = defaultdict(lambda: ZERO)

    for tx in txs:
        origin, s = effect(tx)
        parts, amount = s * tx.participations, s * tx.amount
        day = timezone.localtime(tx.created_at).date()
        if origin == REDEMPTION:
            position.redeemed_participations += parts
            position.redeemed_amount += amount
            parts_by_day[day] -= parts
            contributed_by_day[day] -= amount
        elif origin == FEE:
            position.fee_participations += parts
            position.fees_earned += amount
            parts_by_day[day] += parts
        else:
            position.own_participations += parts
            position.own_contributed += amount
            parts_by_day[day] += parts
            contributed_by_day[day] += amount

    # Los reembolsos se descuentan primero de las participaciones propias.
    position.own_participations = round4(max(position.own_participations - position.redeemed_participations, ZERO))
    position.fee_participations = round4(position.fee_participations)
    position.total_participations = round4(position.own_participations + position.fee_participations)
    position.own_contributed = round4(position.own_contributed)
    position.fees_earned = round4(position.fees_earned)
    position.redeemed_amount = round4(position.redeemed_amount)

    position.movements = [
        MovementRow(
            tx=tx,
            origin=effect(tx)[0],
            label=("Anulación · " if tx.reversal_of_id else "") + ORIGIN_LABELS[effect(tx)[0]],
            sign=-1 if tx.transaction_type == InvestorFundTransaction.SELL else 1,
        )
        for tx in reversed(txs)
    ]

    # Serie historica: valor de la posicion y capital propio en cada valoracion.
    days = sorted(set(parts_by_day) | set(contributed_by_day))
    parts = contributed = ZERO
    idx = 0
    for fecha, nav in valores:
        while idx < len(days) and days[idx] <= fecha:
            parts += parts_by_day[days[idx]]
            contributed += contributed_by_day[days[idx]]
            idx += 1
        if parts > 0 or contributed > 0:
            position.series.append({
                "d": fecha.isoformat(),
                "value": float(round4(parts * (nav or ZERO))),
                "contributed": float(round4(contributed)),
            })

    return position
