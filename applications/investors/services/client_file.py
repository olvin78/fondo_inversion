"""
Ficha del inversor vista por el propio inversor.

Reutiliza el calculo de posiciones del gestor (manager_position), que tiene en
cuenta las anulaciones, y lo presenta en lenguaje de cliente. Nunca expone
cifras de comisiones del fondo ni datos internos (referencias, controles).
"""
from dataclasses import dataclass, field
from decimal import Decimal

from applications.funds.models import Fund, FundPosition
from applications.investors.models import InvestorFundTransaction
from applications.investors.services.investor_file import PROFILE_FIELDS, _merge_series, _threads
from applications.investors.services.manager_position import build_manager_position
from core.utils.decimal import round4

ZERO = Decimal("0.0000")
PALETTE = ["#C5A059", "#0B1F3A", "#3B82F6", "#10B981", "#8B5CF6", "#F59E0B"]
TYPE_LABELS = {
    InvestorFundTransaction.BUY: "Aportación",
    InvestorFundTransaction.SELL: "Reembolso",
    InvestorFundTransaction.BONUS: "Bonificación",
}


@dataclass
class ClientPosition:
    fund: Fund
    participations: Decimal
    nav: Decimal
    nav_date: object
    value: Decimal
    contributed: Decimal          # aportado neto de reembolsos
    color: str = PALETTE[0]
    weight: float = 0.0

    @property
    def result(self) -> Decimal:
        return round4(self.value - self.contributed)

    @property
    def result_pct(self) -> Decimal | None:
        return round4(self.result / self.contributed * 100) if self.contributed > 0 else None

    @property
    def average_price(self) -> Decimal | None:
        return round4(self.contributed / self.participations) if self.participations > 0 and self.contributed > 0 else None


@dataclass
class ClientHolding:
    """Activo de la cartera del fondo, solo con su peso (sin importes)."""
    product: object
    weight: Decimal


@dataclass
class ClientFundPortfolio:
    """Reparto de la cartera de un fondo tal como lo ve el inversor."""
    fund: Fund
    holdings: list = field(default_factory=list)


@dataclass
class ClientMovement:
    tx: InvestorFundTransaction
    label: str
    sign: int        # +1 entra dinero/participaciones, -1 sale
    reversed: bool   # anulado por un movimiento posterior


@dataclass
class ClientFile:
    investor: object
    positions: list = field(default_factory=list)
    fund_portfolios: list = field(default_factory=list)
    movements: list = field(default_factory=list)
    threads: list = field(default_factory=list)
    series: list = field(default_factory=list)
    missing_fields: list = field(default_factory=list)

    @property
    def value(self) -> Decimal:
        return round4(sum((p.value for p in self.positions), ZERO))

    @property
    def contributed(self) -> Decimal:
        return round4(sum((p.contributed for p in self.positions), ZERO))

    @property
    def participations(self) -> Decimal:
        return round4(sum((p.participations for p in self.positions), ZERO))

    @property
    def result(self) -> Decimal:
        return round4(self.value - self.contributed)

    @property
    def result_pct(self) -> Decimal | None:
        return round4(self.result / self.contributed * 100) if self.contributed > 0 else None

    @property
    def nav_date(self):
        dates = [p.nav_date for p in self.positions if p.nav_date]
        return max(dates) if dates else None

    @property
    def first_date(self):
        return self.movements[-1].tx.created_at if self.movements else None

    @property
    def unread_messages(self) -> int:
        """Mensajes del gestor que el inversor aun no ha leido."""
        return sum(1 for t in self.threads for m in t.messages if m.sender.is_staff and not m.is_read)

    @property
    def profile_percent(self) -> int:
        total = len(PROFILE_FIELDS)
        return round((total - len(self.missing_fields)) / total * 100)


def _movement(tx) -> ClientMovement:
    if tx.reversal_of_id:
        original = TYPE_LABELS.get(tx.reversal_of.transaction_type, "movimiento").lower()
        sign = 1 if tx.reversal_of.transaction_type == InvestorFundTransaction.SELL else -1
        return ClientMovement(tx=tx, label=f"Anulación de {original}", sign=sign, reversed=False)
    sign = -1 if tx.transaction_type == InvestorFundTransaction.SELL else 1
    return ClientMovement(tx=tx, label=TYPE_LABELS.get(tx.transaction_type, tx.get_transaction_type_display()),
                          sign=sign, reversed=hasattr(tx, "reversal"))


def _fund_portfolios(funds) -> list:
    """Cartera de cada fondo en porcentaje sobre el coste (sin importes)."""
    fund_ids = [fund.id for fund in funds]
    positions = FundPosition.objects.filter(
        fund_id__in=fund_ids, quantity__gt=0
    ).select_related("product")

    by_fund = {}
    for pos in positions:
        by_fund.setdefault(pos.fund_id, []).append(pos)

    portfolios = []
    for fund in funds:
        rows = by_fund.get(fund.id, [])
        total = sum((pos.quantity * pos.avg_price for pos in rows), ZERO)
        if not rows or not total:
            continue
        holdings = sorted(
            (
                ClientHolding(
                    product=pos.product,
                    weight=round4(pos.quantity * pos.avg_price / total * Decimal("100")),
                )
                for pos in rows
            ),
            key=lambda holding: holding.weight,
            reverse=True,
        )
        portfolios.append(ClientFundPortfolio(fund=fund, holdings=holdings))
    return portfolios


def build_client_file(investor) -> ClientFile:
    cf = ClientFile(investor=investor)
    fund_ids = InvestorFundTransaction.objects.filter(investor=investor).values_list("fund_id", flat=True).distinct()
    funds = Fund.objects.filter(id__in=list(fund_ids)).order_by("name")

    manager_positions = [build_manager_position(fund, investor) for fund in funds]
    for i, mp in enumerate(manager_positions):
        last = mp.fund.valores_diarios.order_by("-fecha").values_list("fecha", flat=True).first()
        # Para el inversor todo lo que tiene es suyo: participaciones totales y lo que aporto.
        cf.positions.append(ClientPosition(
            fund=mp.fund, participations=mp.total_participations, nav=mp.nav, nav_date=last,
            value=mp.value, contributed=mp.net_contributed, color=PALETTE[i % len(PALETTE)],
        ))
    total = cf.value
    for p in cf.positions:
        p.weight = float(p.value / total * 100) if total else 0.0

    cf.fund_portfolios = _fund_portfolios([mp.fund for mp in manager_positions])

    txs = (InvestorFundTransaction.objects.filter(investor=investor)
           .select_related("fund", "reversal_of", "reversal").order_by("-created_at", "-id"))
    cf.movements = [_movement(tx) for tx in txs]
    cf.series = _merge_series(manager_positions)
    cf.threads = _threads(investor)
    cf.missing_fields = [label for name, label in PROFILE_FIELDS.items() if not getattr(investor, name)]
    return cf


def client_threads(investor, q: str = "", category: str = "", has_reply: str = "") -> list:
    """Conversaciones del inversor con filtros (texto, categoria, con o sin respuesta)."""
    threads = _threads(investor)
    q = q.lower()
    if q:
        threads = [t for t in threads if any(
            q in (m.subject or "").lower() or q in (m.message or "").lower() or q in (m.identifier or "").lower()
            for m in t.messages)]
    if category:
        threads = [t for t in threads if t.root.category == category]
    if has_reply == "yes":
        threads = [t for t in threads if t.reply_count]
    elif has_reply == "no":
        threads = [t for t in threads if not t.reply_count]
    return threads


def unread_in(thread) -> int:
    return sum(1 for m in thread.messages if m.sender.is_staff and not m.is_read)
