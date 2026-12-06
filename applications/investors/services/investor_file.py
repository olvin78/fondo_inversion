"""
Expediente de un inversor para el gestor.

Reune su posicion en cada fondo (reutilizando el calculo de
manager_position, que separa aportaciones, comisiones y reembolsos),
la evolucion conjunta, sus movimientos, sus comunicaciones y el estado
de su ficha. La plantilla solo muestra.
"""
from dataclasses import dataclass, field
from decimal import Decimal

from django.db.models import Prefetch

from applications.funds.models import Fund
from applications.investors.models import Communication, InvestorFund, InvestorFundTransaction
from applications.investors.services.inbox import Thread
from applications.investors.services.manager_position import build_manager_position
from core.utils.decimal import round4

ZERO = Decimal("0.0000")

PROFILE_FIELDS = {
    "document_id": "DNI / Pasaporte",
    "phone": "Teléfono",
    "birth_date": "Fecha de nacimiento",
    "address": "Dirección",
    "city": "Ciudad",
    "postal_code": "Código postal",
    "country": "País",
}


@dataclass
class InvestorFile:
    investor: object
    positions: list = field(default_factory=list)
    movements: list = field(default_factory=list)
    threads: list = field(default_factory=list)
    series: list = field(default_factory=list)
    missing_fields: list = field(default_factory=list)
    integrity_issues: list = field(default_factory=list)

    @property
    def value(self) -> Decimal:
        return round4(sum((p.value for p in self.positions), ZERO))

    @property
    def net_contributed(self) -> Decimal:
        return round4(sum((p.net_contributed for p in self.positions), ZERO))

    @property
    def fees_earned(self) -> Decimal:
        return round4(sum((p.fees_earned for p in self.positions), ZERO))

    @property
    def result(self) -> Decimal | None:
        if any(p.result is None for p in self.positions) or not self.positions:
            return None
        return round4(self.value - self.net_contributed)

    @property
    def result_pct(self) -> Decimal | None:
        if self.result is None or self.net_contributed <= 0:
            return None
        return round4(self.result / self.net_contributed * Decimal("100"))

    @property
    def active_positions(self) -> list:
        return [p for p in self.positions if p.total_participations > 0]

    @property
    def allocation(self) -> list:
        """Reparto del valor actual por fondo (para el grafico de diversificacion)."""
        total = self.value
        rows = [
            {"name": p.fund.name, "value": p.value, "weight": round4(p.value / total * 100) if total else ZERO}
            for p in self.positions if p.value > 0
        ]
        return sorted(rows, key=lambda r: r["value"], reverse=True)

    @property
    def allocation_chart(self) -> list:
        return [{"name": r["name"], "value": float(r["value"])} for r in self.allocation]

    @property
    def pending_threads(self) -> int:
        return sum(1 for t in self.threads if t.status == "pending")

    @property
    def profile_percent(self) -> int:
        total = len(PROFILE_FIELDS)
        return round((total - len(self.missing_fields)) / total * 100)

    @property
    def last_movement(self):
        return self.movements[0].tx if self.movements else None


def _merge_series(positions) -> list:
    """Suma las series de cada fondo arrastrando el ultimo valor conocido de cada una."""
    by_fund = [{row["d"]: row for row in p.series} for p in positions if p.series]
    days = sorted({d for series in by_fund for d in series})
    last = [None] * len(by_fund)
    merged = []
    for day in days:
        value = contributed = 0.0
        for i, series in enumerate(by_fund):
            if day in series:
                last[i] = series[day]
            if last[i]:
                value += last[i]["value"]
                contributed += last[i]["contributed"]
        merged.append({"d": day, "value": round(value, 2), "contributed": round(contributed, 2)})
    return merged


def _threads(investor) -> list:
    replies = Communication.objects.select_related("sender").order_by("created_at")
    roots = (
        Communication.objects.filter(investor=investor, parent__isnull=True)
        .select_related("sender")
        .prefetch_related(Prefetch("replies", queryset=replies))
    )
    threads = [Thread(root=c, messages=[c, *c.replies.all()]) for c in roots]
    threads.sort(key=lambda t: t.last.created_at, reverse=True)
    return threads


def _integrity_issues(investor, positions) -> list:
    """Compara la posicion guardada (InvestorFund) con la que resulta de los movimientos."""
    stored = {p.fund_id: p.participations for p in InvestorFund.objects.filter(investor=investor)}
    issues = []
    for p in positions:
        saved = round4(stored.get(p.fund.id, ZERO))
        if abs(saved - p.total_participations) > Decimal("0.0001"):
            issues.append({"fund": p.fund, "expected": p.total_participations, "stored": saved})
    return issues


def build_investor_file(investor) -> InvestorFile:
    file = InvestorFile(investor=investor)

    fund_ids = (
        InvestorFundTransaction.objects.filter(investor=investor).values_list("fund_id", flat=True).distinct()
    )
    funds = Fund.objects.filter(id__in=list(fund_ids)).order_by("name")
    file.positions = [build_manager_position(fund, investor) for fund in funds]

    rows = [row for p in file.positions for row in p.movements]
    rows.sort(key=lambda r: (r.tx.created_at, r.tx.id), reverse=True)
    file.movements = rows

    file.series = _merge_series(file.positions)
    file.threads = _threads(investor)
    file.missing_fields = [label for name, label in PROFILE_FIELDS.items() if not getattr(investor, name)]
    file.integrity_issues = _integrity_issues(investor, file.positions)
    return file

