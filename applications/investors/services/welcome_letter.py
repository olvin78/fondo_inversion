"""
Carta de bienvenida al inversor (documento A4 de dos paginas).

Reune los datos de su primera aportacion (con su propia comision de entrada,
via trade_confirmation) y su situacion de hoy. Sin cifras del fondo ni de
otros inversores.
"""
from dataclasses import dataclass, field
from datetime import date, timedelta

from django.utils import timezone

from applications.investors.models import InvestorFundTransaction as T
from applications.funds.models import Fund
from applications.investors.services.monthly_statement import nav_chart
from applications.investors.services.trade_confirmation import build_trade_confirmation, operations


@dataclass
class WelcomeLetter:
    investor: object
    issued: date
    first: object = None      # TradeConfirmation de la primera aportacion, o None
    portal_url: str = ""
    fund: object = None
    fund_chart: dict = field(default_factory=dict)  # trayectoria del fondo (no la del partícipe)

    @property
    def entry_is_last_point(self) -> bool:
        """Su entrada coincide con el ultimo valor publicado (acaba de entrar)."""
        chart = self.fund_chart
        return bool(chart.get("mark_x")) and chart["mark_x"] == chart["last_x"]

    @property
    def fund_period_label(self) -> str:
        """'Últimos 12 meses' o 'Desde el inicio' si el fondo tiene menos historia."""
        if not self.fund_chart:
            return ""
        first = self.fund_chart["first_date"]
        return "Últimos 12 meses" if (self.issued - first).days >= 360 else f"Desde el {first:%d/%m/%Y}"

    @property
    def document_id(self) -> str:
        return f"FC-BV-{self.investor.client_code or self.investor.pk}"

    @property
    def site_domain(self) -> str:
        """Dominio sin protocolo para mostrar en la carta (p. ej. fondocapital.example.com)."""
        return self.portal_url.split("://", 1)[-1].split("/", 1)[0]

    @property
    def masked_document(self) -> str:
        """DNI con solo los ultimos 4 caracteres visibles (no se expone completo en documentos)."""
        doc = (self.investor.document_id or "").strip()
        return f"•••••{doc[-4:]}" if len(doc) > 4 else (doc or "—")

    @property
    def first_name(self) -> str:
        user = self.investor.user
        return user.first_name or user.get_full_name() or user.username


def build_welcome_letter(investor, portal_url: str = "", today: date | None = None) -> WelcomeLetter:
    letter = WelcomeLetter(investor=investor, issued=today or timezone.localdate(), portal_url=portal_url)
    buys = [op for op in operations(investor, T.BUY) if not T.objects.filter(reversal_of=op).exists()]
    if buys:
        letter.first = build_trade_confirmation(buys[-1], letter.issued)  # la mas antigua
    # Trayectoria del fondo: lo que un nuevo participe puede ver desde el primer dia.
    letter.fund = letter.first.tx.fund if letter.first else Fund.objects.order_by("id").first()
    entry_day = letter.first.day if letter.first else None
    letter.fund_chart = nav_chart(letter.fund, letter.issued - timedelta(days=365), letter.issued, mark_day=entry_day)
    return letter
