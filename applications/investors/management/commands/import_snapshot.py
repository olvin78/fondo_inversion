"""
Carga en LOCAL una foto de produccion (fondo, inversores y participaciones)
para desarrollar con datos reales.

Uso:
    python manage.py import_snapshot --file .local/production_snapshot.json            # solo muestra el plan
    python manage.py import_snapshot --file .local/production_snapshot.json --apply    # lo ejecuta

Que hace con --apply (todo en una transaccion):
  1. Borra los datos de prueba: movimientos, posiciones, avisos, comunicaciones,
     valoraciones, operaciones de cartera y fondos; y las fichas/usuarios de
     inversores que no esten en la foto (salvo cuentas staff y --keep).
  2. Crea el fondo y, para cada inversor, una suscripcion "Saldo importado"
     al NAV de la foto con sus participaciones exactas (sin comision).
  3. Registra la valoracion de hoy con el patrimonio de la foto.

Se niega a ejecutarse con DEBUG=False para no tocar nunca produccion.
"""
import json
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from applications.funds.models import Fund, FundPosition, FundTrade, ValorDiarioFondo
from applications.investors.models import (
    Communication,
    Investor,
    InvestorFund,
    InvestorFundTransaction,
    Notification,
)
from core.utils.decimal import round4

User = get_user_model()


class Command(BaseCommand):
    help = "Carga en local una foto de produccion (solo desarrollo)."

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="Ruta al JSON de la foto.")
        parser.add_argument("--apply", action="store_true", help="Ejecutar (sin esto solo muestra el plan).")
        parser.add_argument(
            "--keep", nargs="*", default=["inversor_local"],
            help="Usuarios no staff que se conservan (sin posiciones). Por defecto: inversor_local.",
        )

    def handle(self, *args, **opts):
        if not settings.DEBUG:
            raise CommandError("Este comando solo se puede usar en desarrollo (DEBUG=True).")

        path = Path(opts["file"])
        if not path.exists():
            raise CommandError(f"No existe {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        fund_data, rows = data["fund"], data["investors"]

        nav = Decimal(fund_data["nav"])
        total_parts = round4(sum(Decimal(r["participations"]) for r in rows))
        snapshot_users = {r["username"] for r in rows}
        keep = set(opts["keep"]) | snapshot_users

        to_remove = Investor.objects.exclude(user__username__in=keep).select_related("user")
        self.stdout.write(self.style.MIGRATE_HEADING("Plan"))
        self.stdout.write(f"  Fondo: {fund_data['name']} · NAV {nav} · patrimonio {fund_data['aum']} €")
        self.stdout.write(f"  Inversores en la foto: {len(rows)} · participaciones {total_parts} "
                          f"(× NAV = {round4(total_parts * nav)} €)")
        self.stdout.write(f"  Se borran: {InvestorFundTransaction.objects.count()} movimientos, "
                          f"{ValorDiarioFondo.objects.count()} valoraciones, {Fund.objects.count()} fondo(s), "
                          f"{Notification.objects.count()} avisos, {Communication.objects.count()} comunicaciones, "
                          f"{FundTrade.objects.count()} operaciones de cartera")
        self.stdout.write(f"  Fichas de inversor que se eliminan: {', '.join(i.user.username for i in to_remove) or 'ninguna'}")

        if not opts["apply"]:
            self.stdout.write(self.style.WARNING("\nSimulacion: no se ha cambiado nada. Usa --apply para ejecutarlo."))
            return

        with transaction.atomic():
            self._wipe(to_remove)
            fund = Fund.objects.create(
                name=fund_data["name"], manager=fund_data.get("manager", ""),
                currency=fund_data.get("currency", "EUR"), is_open=True,
            )
            for row in rows:
                investor = self._investor(row)
                InvestorFundTransaction.objects.create(
                    investor=investor, fund=fund, transaction_type=InvestorFundTransaction.BUY,
                    participations=Decimal(row["participations"]), nav_price=nav,
                    reference="Saldo importado de producción",
                )
            # Valoracion de hoy: el modelo calcula NAV = patrimonio / participaciones.
            ValorDiarioFondo.objects.create(
                fund=fund, fecha=timezone.localdate(),
                capital_interactive_broker=Decimal(fund_data["aum"]), capital_binance=Decimal("0"),
            )

        fund.refresh_from_db()
        valor = fund.valores_diarios.order_by("-fecha").first()
        self.stdout.write(self.style.SUCCESS(
            f"\nImportado: {len(rows)} inversores · {fund.total_participations} participaciones · "
            f"NAV {valor.nav} · patrimonio {valor.valor_total} €"
        ))

    def _wipe(self, investors_to_remove):
        InvestorFundTransaction.objects.all().delete()
        InvestorFund.objects.all().delete()
        Notification.objects.all().delete()
        Communication.objects.all().delete()
        FundTrade.objects.all().delete()
        FundPosition.objects.all().delete()
        ValorDiarioFondo.objects.all().delete()
        Fund.objects.all().delete()
        for inv in investors_to_remove:
            user = inv.user
            inv.delete()
            if not user.is_staff and not user.is_superuser:
                user.delete()

    def _investor(self, row) -> Investor:
        user, created = User.objects.get_or_create(
            username=row["username"],
            defaults={"first_name": row["first_name"], "last_name": row["last_name"]},
        )
        if created:
            user.set_unusable_password()  # cuentas reales: en local no se puede entrar con ellas
            user.save()
        else:
            user.first_name, user.last_name = row["first_name"], row["last_name"]
            user.save(update_fields=["first_name", "last_name"])
        investor, _ = Investor.objects.get_or_create(user=user)
        investor.document_id = row.get("document_id") or None
        investor.save()
        Investor.objects.filter(pk=investor.pk).update(client_code=row["code"])
        investor.refresh_from_db()
        return investor
