"""
Carga la cartera real del fondo y arranca el historico desde hoy.

Lee un JSON local (posiciones, efectivo, Binance y participaciones), crea los
activos y las posiciones de cartera, carga las participaciones de cada inversor
al NAV de hoy (PnL a cero) y registra la valoracion del dia.

Uso:
    python manage.py load_real_portfolio --file .local/real_portfolio_2026-12-06.json          # simula
    python manage.py load_real_portfolio --file .local/real_portfolio_2026-12-06.json --apply  # aplica

Con --apply REEMPLAZA los datos operativos del fondo indicado:
posiciones de cartera, valoraciones, movimientos y posiciones de inversores.
NO toca usuarios, fichas de inversor, avisos, informes ni configuracion del fondo.
"""
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from applications.funds.models import Fund, FundPosition, ValorDiarioFondo
from applications.investors.models import Investor, InvestorFund, InvestorFundTransaction
from applications.products.models import AssetClass, Currency, Product, ProductPrice
from core.utils.decimal import round4

ZERO = Decimal("0.0000")


class Command(BaseCommand):
    help = "Carga la cartera real del fondo desde un JSON local y registra la valoracion de hoy."

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="Ruta al JSON con la cartera real.")
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Aplica los cambios. Sin esta opcion solo muestra el plan.",
        )

    def handle(self, *args, **opts):
        path = Path(opts["file"])
        if not path.exists():
            raise CommandError(f"No existe {path}")

        data = json.loads(path.read_text(encoding="utf-8"))
        fund = Fund.objects.filter(pk=data["fund_id"]).first()
        if not fund:
            raise CommandError(f"No existe el fondo {data['fund_id']}.")

        currencies = {c.code: c for c in Currency.objects.all()}
        asset_classes = {a.code: a for a in AssetClass.objects.all()}
        fx = data["fx"]
        date = datetime.strptime(data["date"], "%Y-%m-%d").date()

        positions = data["positions"]
        investors = data["investors"]

        for row in positions:
            if row["currency"] not in currencies:
                raise CommandError(f"Divisa desconocida: {row['currency']} ({row['ticker']})")
            if row["asset_class"] not in asset_classes:
                raise CommandError(f"Clase de activo desconocida: {row['asset_class']} ({row['ticker']})")

        def to_eur(amount, code):
            if code == "EUR":
                return amount
            if code == "USD":
                return amount / Decimal(fx["EURUSD"])
            if code == "GBP":
                return amount / Decimal(fx["EURGBP"])
            raise CommandError(f"Sin tipo de cambio para {code}")

        # Patrimonio de IBKR: valor de mercado de las posiciones + efectivo.
        ibkr_positions = sum(
            (
                to_eur(Decimal(row["quantity"]) * Decimal(row["last_price"]), row["currency"])
                for row in positions
            ),
            ZERO,
        )
        cash = Decimal(data["cash_ibkr_eur"])
        ibkr_total = round4(ibkr_positions + cash)
        binance = round4(Decimal(data["binance_usd"]) / Decimal(fx["EURUSD"]))
        gross = round4(ibkr_total + binance)

        total_parts = round4(sum(Decimal(row["participations"]) for row in investors))
        if total_parts <= 0:
            raise CommandError("Las participaciones totales deben ser mayores que cero.")
        nav = round4(gross / total_parts)

        investor_rows = []
        for row in investors:
            investor = Investor.objects.filter(user__username=row["username"]).select_related("user").first()
            if not investor:
                raise CommandError(f"No existe la ficha de inversor para '{row['username']}'.")
            parts = Decimal(row["participations"])
            investor_rows.append((investor, parts, round4(parts * nav)))

        # ------------------------- plan -------------------------
        self.stdout.write(self.style.MIGRATE_HEADING("Plan"))
        self.stdout.write(f"  Fondo: {fund.pk} · {fund.name}")
        self.stdout.write(f"  Fecha: {date}")
        self.stdout.write(f"  Posiciones: {len(positions)} activos · valor de mercado {round4(ibkr_positions)} €")
        self.stdout.write(f"  Efectivo IBKR: {round4(cash)} €")
        self.stdout.write(f"  Capital IBKR: {ibkr_total} €")
        self.stdout.write(f"  Capital Binance: {binance} €")
        self.stdout.write(f"  Patrimonio bruto: {gross} €")
        self.stdout.write(f"  Participaciones: {total_parts} · NAV: {nav}")
        for investor, parts, value in investor_rows:
            self.stdout.write(f"    - {investor.user.username:<18} {parts:>12} part. → {value} €")

        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING("Se reemplaza del fondo"))
        self.stdout.write(
            f"  {FundPosition.objects.filter(fund=fund).count()} posiciones de cartera, "
            f"{ValorDiarioFondo.objects.filter(fund=fund).count()} valoraciones, "
            f"{InvestorFundTransaction.objects.filter(fund=fund).count()} movimientos, "
            f"{InvestorFund.objects.filter(fund=fund).count()} posiciones de inversor."
        )

        if not opts["apply"]:
            self.stdout.write("")
            self.stdout.write(
                self.style.WARNING("Simulacion: no se ha cambiado nada. Usa --apply para aplicarlo.")
            )
            return

        # ------------------------- apply -------------------------
        with transaction.atomic():
            InvestorFundTransaction.objects.filter(fund=fund, reversal_of__isnull=False).delete()
            InvestorFundTransaction.objects.filter(fund=fund).delete()
            InvestorFund.objects.filter(fund=fund).delete()
            ValorDiarioFondo.objects.filter(fund=fund).delete()
            FundPosition.objects.filter(fund=fund).delete()

            now = timezone.now()
            for row in positions:
                product, _ = Product.objects.update_or_create(
                    ticker=row["ticker"],
                    defaults={
                        "name": row["name"],
                        "asset_class": asset_classes[row["asset_class"]],
                        "currency": currencies[row["currency"]],
                        "is_active": True,
                    },
                )
                FundPosition.objects.update_or_create(
                    fund=fund,
                    product=product,
                    defaults={
                        "quantity": Decimal(row["quantity"]),
                        "avg_price": Decimal(row["avg_price"]),
                    },
                )
                # Evita duplicar el precio si se vuelve a aplicar la misma foto.
                ProductPrice.objects.filter(product=product, date__date=date).delete()
                ProductPrice.objects.create(
                    product=product, price=Decimal(row["last_price"]), date=now
                )

            for investor, parts, _value in investor_rows:
                InvestorFundTransaction.objects.create(
                    investor=investor,
                    fund=fund,
                    transaction_type=InvestorFundTransaction.BUY,
                    participations=parts,
                    nav_price=nav,
                    reference=f"Carga inicial de cartera real ({date:%d/%m/%Y})",
                )

            # El modelo calcula participaciones, comision, patrimonio neto y NAV.
            valor = ValorDiarioFondo.objects.create(
                fund=fund,
                fecha=date,
                capital_interactive_broker=ibkr_total,
                capital_binance=binance,
            )

        fund.refresh_from_db()
        self.stdout.write("")
        self.stdout.write(
            self.style.SUCCESS(
                f"Fondo cargado: {len(positions)} activos · {len(investor_rows)} inversores · "
                f"{fund.total_participations} participaciones · NAV {valor.nav} · "
                f"patrimonio {valor.valor_total} €"
            )
        )
