"""
Deja el fondo a cero para empezar a introducir datos reales.

Borra el historico operativo del fondo:
- valoraciones diarias (ValorDiarioFondo)
- operaciones de cartera (FundTrade / FundPosition)
- posiciones de inversores (InvestorFund)
- movimientos de inversores (InvestorFundTransaction)
- cobros de comision (ManagementFeePayment)

NO toca:
- usuarios
- inversores (se conservan sus fichas)
- avisos e informes (Notification / Communication)
- configuracion del fondo (nombre, comisiones, riesgo, etc.)

Uso:
    python manage.py reset_fund_data              # simula (no cambia nada)
    python manage.py reset_fund_data --yes        # aplica el borrado
    python manage.py reset_fund_data --fund 4 --yes
"""
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from applications.funds.models import (
    Fund,
    FundPosition,
    FundTrade,
    ManagementFeePayment,
    ValorDiarioFondo,
)
from applications.investors.models import InvestorFund, InvestorFundTransaction

ZERO = Decimal("0.0000")


class Command(BaseCommand):
    help = "Borra el historico operativo del fondo y lo deja a cero (conserva usuarios, inversores e informes)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--fund",
            type=int,
            help="ID del fondo a limpiar. Si no se indica, se limpian todos.",
        )
        parser.add_argument(
            "--yes",
            action="store_true",
            help="Confirma el borrado. Sin esta opcion solo muestra lo que se borraria.",
        )

    def handle(self, *args, **options):
        funds = Fund.objects.order_by("id")
        if options["fund"]:
            funds = funds.filter(pk=options["fund"])
        funds = list(funds)

        if not funds:
            raise CommandError("No hay ningun fondo que limpiar.")

        total = {
            "valoraciones": 0,
            "movimientos": 0,
            "posiciones": 0,
            "operaciones_cartera": 0,
            "posiciones_cartera": 0,
            "cobros_comision": 0,
        }

        for fund in funds:
            counts = self._counts(fund)
            for key in total:
                total[key] += counts[key]
            self.stdout.write(
                f"Fondo {fund.pk} · {fund.name}: "
                f"{counts['valoraciones']} valoraciones, "
                f"{counts['movimientos']} movimientos, "
                f"{counts['posiciones']} posiciones, "
                f"{counts['operaciones_cartera']} operaciones de cartera, "
                f"{counts['posiciones_cartera']} posiciones de cartera, "
                f"{counts['cobros_comision']} cobros de comision."
            )

        if not options["yes"]:
            self.stdout.write(
                self.style.WARNING(
                    "Simulacion: no se ha cambiado nada. Repite con --yes para aplicar."
                )
            )
            return

        with transaction.atomic():
            for fund in funds:
                self._reset(fund)

        self.stdout.write(
            self.style.SUCCESS(
                "Fondo a cero. Borrados: "
                f"{total['valoraciones']} valoraciones, "
                f"{total['movimientos']} movimientos, "
                f"{total['posiciones']} posiciones, "
                f"{total['operaciones_cartera']} operaciones de cartera, "
                f"{total['posiciones_cartera']} posiciones de cartera, "
                f"{total['cobros_comision']} cobros de comision. "
                "Usuarios, inversores, informes y configuracion del fondo se conservan."
            )
        )

    @staticmethod
    def _counts(fund):
        return {
            "valoraciones": ValorDiarioFondo.objects.filter(fund=fund).count(),
            "movimientos": InvestorFundTransaction.objects.filter(fund=fund).count(),
            "posiciones": InvestorFund.objects.filter(fund=fund).count(),
            "operaciones_cartera": FundTrade.objects.filter(fund=fund).count(),
            "posiciones_cartera": FundPosition.objects.filter(fund=fund).count(),
            "cobros_comision": ManagementFeePayment.objects.filter(fund=fund).count(),
        }

    @staticmethod
    def _reset(fund):
        # Los cobros de comision protegen su movimiento: se borran primero.
        ManagementFeePayment.objects.filter(fund=fund).delete()

        # Las anulaciones protegen el movimiento original: se borran antes.
        InvestorFundTransaction.objects.filter(fund=fund, reversal_of__isnull=False).delete()
        InvestorFundTransaction.objects.filter(fund=fund).delete()

        InvestorFund.objects.filter(fund=fund).delete()
        ValorDiarioFondo.objects.filter(fund=fund).delete()
        FundTrade.objects.filter(fund=fund).delete()
        FundPosition.objects.filter(fund=fund).delete()

        fund.nav_actual = ZERO
        fund.participations = ZERO
        fund.save(update_fields=["nav_actual", "participations"])
