"""
Informe personalizado: la posicion de un inversor entre dos fechas que elige.

Para cada fondo: participaciones y valor al inicio y al final (con el ultimo
valor liquidativo publicado en cada fecha), aportaciones y reembolsos del
periodo y el rendimiento resultante:

    rendimiento = valor final - valor inicial - aportaciones + reembolsos

El porcentaje se calcula sobre el capital en juego (valor inicial + aportaciones).
Las anulaciones se tienen en cuenta igual que en el resto del sistema
(manager_position.effect). No incluye datos de comisiones del fondo.
"""
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from applications.funds.models import Fund
from applications.investors.models import InvestorFundTransaction
from applications.investors.services.manager_position import OWN, REDEMPTION, effect
from core.utils.decimal import round4

ZERO = Decimal("0.0000")
FIRST_PAGE_ROWS = 3   # movimientos que caben en la primera pagina A4
PAGE_ROWS = 27         # movimientos por pagina de detalle
TYPE_LABELS = {
    InvestorFundTransaction.BUY: "Aportación",
    InvestorFundTransaction.SELL: "Reembolso",
    InvestorFundTransaction.BONUS: "Bonificación",
}


@dataclass
class FundPeriod:
    fund: Fund
    parts_start: Decimal = ZERO
    parts_end: Decimal = ZERO
    nav_start: Decimal | None = None
    nav_end: Decimal | None = None
    contributions: Decimal = ZERO
    redemptions: Decimal = ZERO

    @property
    def value_start(self) -> Decimal:
        return round4(self.parts_start * (self.nav_start or ZERO))

    @property
    def value_end(self) -> Decimal:
        return round4(self.parts_end * (self.nav_end or ZERO))

    @property
    def nav_change_pct(self) -> Decimal | None:
        if not self.nav_start or not self.nav_end:
            return None
        return round4((self.nav_end / self.nav_start - 1) * 100)


@dataclass
class PeriodReport:
    investor: object
    start: date
    end: date
    funds: list = field(default_factory=list)
    movements: list = field(default_factory=list)   # [{"tx", "label", "sign"}]

    def _sum(self, attr) -> Decimal:
        return round4(sum((getattr(f, attr) for f in self.funds), ZERO))

    @property
    def value_start(self): return self._sum("value_start")

    @property
    def value_end(self): return self._sum("value_end")

    @property
    def contributions(self): return self._sum("contributions")

    @property
    def redemptions(self): return self._sum("redemptions")

    @property
    def parts_start(self): return self._sum("parts_start")

    @property
    def parts_end(self): return self._sum("parts_end")

    @property
    def result(self) -> Decimal:
        return round4(self.value_end - self.value_start - self.contributions + self.redemptions)

    @property
    def result_pct(self) -> Decimal | None:
        base = self.value_start + self.contributions
        return round4(self.result / base * 100) if base > 0 else None

    @property
    def close_before(self) -> date:
        """Dia cuyo cierre es el valor inicial."""
        return self.start - timedelta(days=1)

    @property
    def net_flow(self) -> Decimal:
        return self.contributions - self.redemptions

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    @property
    def shown_movements(self):
        return self.movements[:FIRST_PAGE_ROWS]

    @property
    def hidden_movements(self) -> int:
        return max(len(self.movements) - FIRST_PAGE_ROWS, 0)

    @property
    def detail_pages(self) -> list:
        """Si no caben en la primera pagina, todos los movimientos en paginas de detalle."""
        if not self.hidden_movements:
            return []
        rows = self.movements
        return [rows[i:i + PAGE_ROWS] for i in range(0, len(rows), PAGE_ROWS)]

    @property
    def total_pages(self) -> int:
        return 1 + len(self.detail_pages)

    @property
    def main_fund(self):
        return max(self.funds, key=lambda f: f.value_end).fund if self.funds else None

    @property
    def flow_status(self) -> str:
        if self.contributions > 0 and self.redemptions > 0:
            return "both"
        if self.contributions > 0:
            return "in"
        if self.redemptions > 0:
            return "out"
        return "none"


def _nav_on(fund, day):
    """Ultimo valor liquidativo publicado en o antes de `day`."""
    return fund.valores_diarios.filter(fecha__lte=day).order_by("-fecha").values_list("nav", flat=True).first()


def build_period_report(investor, start: date, end: date) -> PeriodReport:
    if start > end:
        start, end = end, start
    report = PeriodReport(investor=investor, start=start, end=end)
    txs = list(InvestorFundTransaction.objects.filter(investor=investor)
               .select_related("fund", "reversal_of").order_by("created_at", "id"))
    by_fund = {}
    for tx in txs:
        day = timezone.localtime(tx.created_at).date()
        if day > end:
            continue
        fp = by_fund.setdefault(tx.fund_id, FundPeriod(fund=tx.fund))
        origin, sign = effect(tx)
        parts = sign * tx.participations * (-1 if origin == REDEMPTION else 1)
        if day < start:
            fp.parts_start += parts
        fp.parts_end += parts
        if day >= start:
            if origin == OWN:
                fp.contributions += sign * tx.amount
            elif origin == REDEMPTION:
                fp.redemptions += sign * tx.amount
            tx_sign = -1 if tx.transaction_type == InvestorFundTransaction.SELL else 1
            if tx.reversal_of_id:
                tx_sign = -1 if tx.reversal_of.transaction_type != InvestorFundTransaction.SELL else 1
                label = "Anulación de " + TYPE_LABELS.get(tx.reversal_of.transaction_type, "movimiento").lower()
            else:
                label = TYPE_LABELS.get(tx.transaction_type, tx.get_transaction_type_display())
            report.movements.append({"tx": tx, "day": day, "label": label, "sign": tx_sign})

    for fp in sorted(by_fund.values(), key=lambda f: f.fund.name):
        fp.parts_start, fp.parts_end = round4(fp.parts_start), round4(fp.parts_end)
        fp.contributions, fp.redemptions = round4(fp.contributions), round4(fp.redemptions)
        # Valor inicial: cierre del dia anterior al periodo.
        fp.nav_start, fp.nav_end = _nav_on(fp.fund, start - timedelta(days=1)), _nav_on(fp.fund, end)
        if fp.parts_start or fp.parts_end or fp.contributions or fp.redemptions:
            report.funds.append(fp)
    report.movements.reverse()  # mas recientes primero
    return report


def default_range(investor, today: date) -> tuple[date, date]:
    """Por defecto: desde el primer movimiento (o el 1 de enero) hasta hoy."""
    first = (InvestorFundTransaction.objects.filter(investor=investor)
             .order_by("created_at").values_list("created_at", flat=True).first())
    start = timezone.localtime(first).date() if first else date(today.year, 1, 1)
    return start, today


def presets(investor, today: date) -> list:
    """Periodos rapidos para el selector: [(etiqueta, inicio, fin)]."""
    first_of_month = today.replace(day=1)
    last_month_end = first_of_month - timedelta(days=1)
    quarter_start = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
    start_all, _ = default_range(investor, today)
    return [
        ("Este mes", first_of_month, today),
        ("Mes anterior", last_month_end.replace(day=1), last_month_end),
        ("Este trimestre", quarter_start, today),
        ("Este año", date(today.year, 1, 1), today),
        ("Año anterior", date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)),
        ("Desde el inicio", start_all, today),
    ]
