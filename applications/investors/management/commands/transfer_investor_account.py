"""
Traspasa la posicion de inversor de un usuario a otro.

Uso tipico: mover las participaciones y comisiones del gestor desde la
cuenta tecnica 'admin' a su cuenta personal 'olvin'.

    python manage.py transfer_investor_account --from admin --to olvin           # simulacion
    python manage.py transfer_investor_account --from admin --to olvin --apply   # aplica

Se mueven: transacciones, posiciones (InvestorFund, fusionadas por fondo),
notificaciones y comunicaciones del perfil de inversor. Los mensajes enviados
por el usuario origen conservan su remitente. Si el perfil origen queda vacio,
se elimina.
"""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from applications.investors.models import (
    Communication,
    Investor,
    InvestorFund,
    InvestorFundTransaction,
    Notification,
)
from core.utils.decimal import round4


class Command(BaseCommand):
    help = "Traspasa la posición de inversor (transacciones, posiciones, avisos) de un usuario a otro."

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="source", required=True, help="Usuario origen (ej: admin)")
        parser.add_argument("--to", dest="target", required=True, help="Usuario destino (ej: olvin)")
        parser.add_argument("--apply", action="store_true", help="Aplica los cambios. Sin esta opción solo simula.")

    def handle(self, *args, source, target, apply, **options):
        User = get_user_model()
        try:
            source_user = User.objects.get(username=source)
            target_user = User.objects.get(username=target)
        except User.DoesNotExist as exc:
            raise CommandError(f"Usuario no encontrado: {exc}")
        if source_user == target_user:
            raise CommandError("El usuario origen y destino son el mismo.")

        source_inv = Investor.objects.filter(user=source_user).first()
        if not source_inv:
            self.stdout.write(self.style.WARNING(f"'{source}' no tiene perfil de inversor. Nada que traspasar."))
            return

        txs = InvestorFundTransaction.objects.filter(investor=source_inv)
        positions = InvestorFund.objects.filter(investor=source_inv).select_related("fund")
        notifications = Notification.objects.filter(investor=source_inv)
        communications = Communication.objects.filter(investor=source_inv)

        mode = "APLICANDO" if apply else "SIMULACIÓN (usa --apply para aplicar)"
        self.stdout.write(self.style.MIGRATE_HEADING(f"{mode}: {source} -> {target}"))
        self.stdout.write(f"  Transacciones:   {txs.count()}")
        for fund_name, count in self._count_by_fund(txs):
            self.stdout.write(f"    · {fund_name}: {count}")
        self.stdout.write(f"  Posiciones:      {positions.count()}")
        for pos in positions:
            self.stdout.write(f"    · {pos.fund.name}: {pos.participations} part.")
        self.stdout.write(f"  Notificaciones:  {notifications.count()}")
        self.stdout.write(f"  Comunicaciones:  {communications.count()}")

        if not apply:
            return

        with transaction.atomic():
            target_inv, created = Investor.objects.get_or_create(user=target_user)
            if created:
                self.stdout.write(f"  Creado perfil de inversor para '{target}' ({target_inv.client_code}).")

            for pos in positions.select_for_update():
                dest, _ = InvestorFund.objects.select_for_update().get_or_create(
                    investor=target_inv,
                    fund=pos.fund,
                    defaults={"participations": Decimal("0"), "average_price": Decimal("0")},
                )
                total_parts = dest.participations + pos.participations
                if total_parts > 0:
                    dest.average_price = round4(
                        (dest.participations * dest.average_price + pos.participations * pos.average_price)
                        / total_parts
                    )
                dest.participations = round4(total_parts)
                dest.save()
                pos.delete()

            moved = txs.update(investor=target_inv)
            notifications.update(investor=target_inv)
            communications.update(investor=target_inv)

            if not source_inv.fund_transactions.exists() and not source_inv.fund_positions.exists():
                source_inv.delete()
                self.stdout.write(f"  Eliminado el perfil de inversor vacío de '{source}'.")

        self.stdout.write(self.style.SUCCESS(f"Hecho: {moved} transacciones traspasadas a '{target}'."))

    @staticmethod
    def _count_by_fund(qs):
        from django.db.models import Count

        return [
            (row["fund__name"], row["n"])
            for row in qs.values("fund__name").annotate(n=Count("id")).order_by("fund__name")
        ]
