"""
Confirmacion de una operacion (suscripcion o reembolso) del inversor.

Calcula todo lo que muestra el documento A4 de compra/venta, para que la
plantilla solo pinte:
  - detalle de la operacion (importe entregado, su comision de entrada, neto,
    valor liquidativo aplicado, participaciones),
  - su posicion en el fondo antes, despues y hoy,
  - como ha evolucionado la operacion desde entonces,
  - grafico del valor de la participacion con la operacion marcada.

La comision que se muestra es solo la del propio inversor en esa compra
(la que pago), nunca cifras del fondo ni de otros inversores.
"""
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from applications.investors.models import InvestorFundTransaction as T
from applications.investors.services.manager_position import FEE, OWN, classify
from applications.investors.services.monthly_statement import nav_chart

ZERO = Decimal("0")
KINDS = {
    T.BUY: {"code": "BUY_REPORT", "title": "Confirmación de suscripción", "short": "Compra",
            "verb": "suscripción", "doc": "SU"},
    T.SELL: {"code": "SELL_REPORT", "title": "Confirmación de reembolso", "short": "Venta",
             "verb": "reembolso", "doc": "RE"},
}


def operations(investor, kind: str):
    """Operaciones del tipo dado que pueden confirmarse (sin anulaciones ni abonos de comisiones)."""
    qs = (T.objects.filter(investor=investor, transaction_type=kind, reversal_of__isnull=True)
          .select_related("fund").order_by("-created_at", "-id"))
    return [tx for tx in qs if classify(tx) != FEE]


@dataclass
class TradeConfirmation:
    tx: T
    issued: date
    day: date = None
    fee: Decimal = ZERO
    fee_pct: Decimal | None = None
    parts_before: Decimal = ZERO
    parts_after: Decimal = ZERO
    parts_now: Decimal = ZERO
    contributed_before: Decimal = ZERO
    contributed_after: Decimal = ZERO
    contributed_now: Decimal = ZERO
    nav_now: Decimal = ZERO
    nav_now_date: date | None = None
    reversed_on: date | None = None
    cost_sold: Decimal = ZERO  # venta: capital invertido que corresponde a lo reembolsado (coste medio)
    chart: dict = field(default_factory=dict)

    # --- Textos segun el tipo ---
    @property
    def is_buy(self) -> bool:
        return self.tx.transaction_type == T.BUY

    @property
    def meta(self) -> dict:
        return KINDS[self.tx.transaction_type]

    @property
    def document_id(self) -> str:
        code = self.tx.investor.client_code or self.tx.investor.pk
        return f"FC-{self.meta['doc']}-{code}-{self.tx.pk:05d}"

    # --- Importes de la operacion ---
    @property
    def net(self) -> Decimal:
        """Invertido (compra) o reembolsado (venta)."""
        return self.tx.amount

    @property
    def gross(self) -> Decimal:
        """Importe entregado por el inversor (compra: neto + su comision de entrada)."""
        return self.tx.amount + self.fee

    # --- Valores ---
    @property
    def value_before(self) -> Decimal:
        return self.parts_before * self.tx.nav_price

    @property
    def value_after(self) -> Decimal:
        return self.parts_after * self.tx.nav_price

    @property
    def value_now(self) -> Decimal:
        return self.parts_now * self.nav_now

    @property
    def parts_delta(self) -> Decimal:
        return self.parts_after - self.parts_before

    @property
    def nav_change_pct(self):
        if not self.nav_now or not self.tx.nav_price:
            return None
        return ((self.nav_now / self.tx.nav_price - 1) * 100).quantize(Decimal("0.01"))

    @property
    def position_result(self) -> Decimal:
        """Ganancia de su posicion de hoy sobre el capital que sigue invertido."""
        return (self.value_now - self.contributed_now).quantize(Decimal("0.01"))

    @property
    def realized_gain(self) -> Decimal:
        """Venta: importe reembolsado - capital invertido que recupera."""
        return (self.net - self.cost_sold).quantize(Decimal("0.01"))

    @property
    def realized_gain_pct(self):
        return (self.realized_gain / self.cost_sold * 100).quantize(Decimal("0.01")) if self.cost_sold else None

    @property
    def operation_value_now(self) -> Decimal:
        """Lo que valen hoy las participaciones de esta operacion."""
        return self.tx.participations * self.nav_now

    @property
    def operation_result(self) -> Decimal:
        """Compra: valor hoy - invertido. Venta: lo que se evito/perdio respecto a hoy (reembolsado - valor hoy)."""
        diff = self.operation_value_now - self.net if self.is_buy else self.net - self.operation_value_now
        return diff.quantize(Decimal("0.01"))


def build_trade_confirmation(tx: T, today: date | None = None) -> TradeConfirmation:
    today = today or timezone.localdate()
    c = TradeConfirmation(tx=tx, issued=today, day=timezone.localtime(tx.created_at).date())
    c.reversed_on = _reversed_on(tx)
    if c.is_buy:
        c.fee = _own_entry_fee(tx)
        if c.fee and c.gross:
            c.fee_pct = c.fee / c.gross * 100

    history = list(T.objects.filter(investor=tx.investor, fund=tx.fund).order_by("created_at", "id"))
    reversed_ids = {t.reversal_of_id for t in history if t.reversal_of_id}
    # Las anulaciones y lo anulado se cancelan: no cuentan (salvo la propia operacion del documento).
    upto = history[: next(k for k, t in enumerate(history) if t.pk == tx.pk) + 1]
    live = [t for t in upto if not t.reversal_of_id and (t.pk not in reversed_ids or t.pk == tx.pk)]
    c.parts_before, c.contributed_before, _ = _walk(live[:-1])
    c.parts_after, c.contributed_after, c.cost_sold = _walk(live)
    c.parts_now, c.contributed_now, _ = _walk([t for t in history if not t.reversal_of_id and t.pk not in reversed_ids])

    latest = tx.fund.valores_diarios.filter(fecha__lte=today).order_by("-fecha").first()
    if latest:
        c.nav_now, c.nav_now_date = latest.nav, latest.fecha
    start = min(c.day - timedelta(days=180), today - timedelta(days=365))
    c.chart = nav_chart(tx.fund, start, today, mark_day=c.day)
    return c


def _walk(txs) -> tuple[Decimal, Decimal, Decimal]:
    """
    Recorre los movimientos y devuelve (participaciones, capital invertido, coste de la ultima venta).
    Capital invertido a coste medio: una compra suma su importe; una venta resta la parte
    proporcional del capital (no el importe cobrado), asi nunca queda negativo y la
    diferencia es la ganancia realizada. Las comisiones cobradas suman participaciones sin coste.
    """
    parts = cost = last_cost = ZERO
    for t in txs:
        if t.transaction_type == T.SELL:
            last_cost = cost * t.participations / parts if parts else ZERO
            cost -= last_cost
            parts -= t.participations
        else:
            parts += t.participations
            if classify(t) == OWN:
                cost += t.amount
            last_cost = ZERO
    return parts, cost, last_cost


def _reversed_on(tx: T):
    rev = T.objects.filter(reversal_of=tx).first()
    return timezone.localtime(rev.created_at).date() if rev else None


def _own_entry_fee(tx: T) -> Decimal:
    """Comision de entrada que pago el inversor en esta compra (se registra aparte, en la cuenta del gestor)."""
    window = (tx.created_at - timedelta(seconds=30), tx.created_at + timedelta(seconds=30))
    fee_tx = (T.objects.filter(fund=tx.fund, created_at__range=window, reversal_of__isnull=True,
                               reference__iendswith=f"de la transacción de {tx.investor.user.username}")
              .exclude(pk=tx.pk).first())
    return fee_tx.amount if fee_tx else ZERO
