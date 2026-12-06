"""
Extracto mensual del inversor: todo lo que necesita saber de su inversion en un mes.

Se apoya en period_report (mismo calculo, ya verificado) para:
  - el mes elegido (valor inicial y final, aportaciones, reembolsos, rendimiento),
  - lo que va de ano y desde el inicio.
Anade el grafico del valor de la participacion (SVG generado aqui, sin logica en
la plantilla) y los datos de identificacion del documento.
No incluye cifras de comisiones del fondo.
"""
import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta

from django.utils import timezone

from applications.investors.models import InvestorFundTransaction
from applications.investors.services.period_report import build_period_report, default_range

MONTHS_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
             "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
CHART_W, CHART_H, CHART_PAD = 520, 120, 6
MAX_ROWS = 3  # filas de movimientos que caben en la pagina A4


@dataclass
class MonthlyStatement:
    investor: object
    year: int
    month: int
    issued: date
    month_report: object = None
    ytd_report: object = None
    total_report: object = None
    chart: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{MONTHS_ES[self.month - 1]} de {self.year}"

    @property
    def start(self):
        return self.month_report.start

    @property
    def end(self):
        return self.month_report.end

    @property
    def is_partial(self) -> bool:
        """El mes aun no ha terminado: datos hasta hoy."""
        return self.end < date(self.year, self.month, calendar.monthrange(self.year, self.month)[1])

    @property
    def main_fund(self):
        funds = self.month_report.funds
        return max(funds, key=lambda f: f.value_end).fund if funds else None

    # --- Capital aportado: cuanto llevaba aportado antes del mes y cuanto al cierre ---
    @property
    def contributed_end(self):
        t = self.total_report
        return (t.contributions - t.redemptions) if t else self.month_report.contributions - self.month_report.redemptions

    @property
    def contributed_start(self):
        m = self.month_report
        return self.contributed_end - (m.contributions - m.redemptions)

    @property
    def parts_change(self):
        return self.month_report.parts_end - self.month_report.parts_start

    @property
    def last_contribution(self):
        """Ultima aportacion (no anulada) hasta el cierre del mes: (fecha, importe) o None."""
        txs = (InvestorFundTransaction.objects
               .filter(investor=self.investor, transaction_type=InvestorFundTransaction.BUY,
                       reversal_of__isnull=True, reversal__isnull=True)
               .order_by("-created_at"))
        for tx in txs:
            day = timezone.localtime(tx.created_at).date()
            if day <= self.end:
                return {"date": day, "amount": tx.amount}
        return None

    @property
    def contribution_status(self) -> str:
        """'none' (ni aporto ni retiro), 'in' (aporto), 'out' (retiro) o 'both'."""
        m = self.month_report
        if m.contributions > 0 and m.redemptions > 0:
            return "both"
        if m.contributions > 0:
            return "in"
        if m.redemptions > 0:
            return "out"
        return "none"

    @property
    def shown_movements(self) -> list:
        return self.month_report.movements[:MAX_ROWS]

    @property
    def hidden_movements(self) -> int:
        return max(len(self.month_report.movements) - MAX_ROWS, 0)

    @property
    def document_id(self) -> str:
        return f"FC-EM-{self.investor.client_code or self.investor.pk}-{self.year}{self.month:02d}"


def _chart(fund, end: date) -> dict:
    """Polilinea SVG del valor de la participacion en los 12 meses hasta `end`."""
    return nav_chart(fund, date(end.year - 1, end.month, 1), end)


def nav_chart(fund, start: date, end: date, mark_day: date | None = None,
              w: int = CHART_W, h: int = CHART_H, pad: int = CHART_PAD) -> dict:
    """
    Grafico SVG (sin JS) del valor de la participacion entre dos fechas.
    mark_day: dia a senalar (p. ej. una operacion); se coloca en el valor mas cercano.
    """
    if fund is None:
        return {}
    rows = list(fund.valores_diarios.filter(fecha__gte=start, fecha__lte=end)
                .order_by("fecha").values_list("fecha", "nav"))
    rows = [(d, float(n)) for d, n in rows if n]
    if len(rows) < 2:
        return {}
    lo, hi = min(n for _, n in rows), max(n for _, n in rows)
    span_y = (hi - lo) or 1.0
    t0, t1 = rows[0][0].toordinal(), rows[-1][0].toordinal()
    span_x = (t1 - t0) or 1

    def xy(d, n):
        x = pad + (d.toordinal() - t0) / span_x * (w - 2 * pad)
        y = pad + (1 - (n - lo) / span_y) * (h - 2 * pad)
        return f"{x:.1f}", f"{y:.1f}"

    pts = [",".join(xy(d, n)) for d, n in rows]
    line = " ".join(pts)
    area = f"{pad},{h - pad} {line} {w - pad:.1f},{h - pad}"
    chart = {
        "w": w, "h": h, "line": line, "area": area,
        "last_x": pts[-1].split(",")[0], "last_y": pts[-1].split(",")[1],
        "min": lo, "max": hi, "first_date": rows[0][0], "last_date": rows[-1][0],
        "change_pct": (rows[-1][1] / rows[0][1] - 1) * 100,
        "last_nav": rows[-1][1],
    }
    # Tolerancia de una semana: una operacion en fin de semana cae en el valor publicado mas cercano.
    if mark_day and rows[0][0] - timedelta(days=7) <= mark_day <= rows[-1][0]:
        d, n = min(rows, key=lambda r: abs(r[0].toordinal() - mark_day.toordinal()))
        chart["mark_x"], chart["mark_y"] = xy(d, n)
    return chart


def available_months(investor, today: date) -> list:
    """Meses con datos, del mas reciente al mas antiguo: [(year, month, etiqueta)]."""
    first, _ = default_range(investor, today)
    months, y, m = [], today.year, today.month
    while (y, m) >= (first.year, first.month):
        months.append((y, m, f"{MONTHS_ES[m - 1].capitalize()} {y}"))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return months or [(today.year, today.month, f"{MONTHS_ES[today.month - 1].capitalize()} {today.year}")]


def build_monthly_statement(investor, year: int, month: int, today: date | None = None) -> MonthlyStatement:
    today = today or timezone.localdate()
    start = date(year, month, 1)
    end = min(date(year, month, calendar.monthrange(year, month)[1]), today)
    st = MonthlyStatement(investor=investor, year=year, month=month, issued=today)
    st.month_report = build_period_report(investor, start, end)
    st.ytd_report = build_period_report(investor, date(year, 1, 1), end)
    first, _ = default_range(investor, today)
    has_movements = InvestorFundTransaction.objects.filter(investor=investor).exists()
    st.total_report = build_period_report(investor, first, end) if has_movements else None
    st.chart = _chart(st.main_fund, end)
    return st
