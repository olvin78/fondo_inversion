"""
Historial de DEMOSTRACION para ver los graficos con movimiento (solo en local).

    python manage.py demo_history            # simula (no cambia nada)
    python manage.py demo_history --apply    # genera el historial
    python manage.py demo_history --undo     # lo deshace y deja los datos como estaban

Que hace (--apply):
  1. Guarda los valores originales en .local/demo_history_backup.json.
  2. Fecha los saldos importados ("Saldo importado de produccion") al inicio del ano
     simulado, a un valor de participacion inicial inventado.
  3. Crea un valor liquidativo por dia laborable durante un ano (paseo aleatorio
     con semilla fija) que termina EXACTAMENTE en el valor real de hoy.

No cambia las participaciones de nadie ni la valoracion real de hoy.
Se niega a ejecutarse con DEBUG=False: estos datos nunca deben llegar a produccion.
"""
import json
import math
import random
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from applications.funds.models import Fund, ValorDiarioFondo
from applications.investors.models import InvestorFundTransaction

BACKUP = Path(settings.BASE_DIR) / ".local" / "demo_history_backup.json"
IMPORT_REF = "Saldo importado de producción"
DAYS = 365
YEAR_RETURN = 0.09       # el ano simulado sube un 9 %
DAILY_VOL = 0.006        # volatilidad diaria (~9.5 % anual)
SEED = 20261206


class Command(BaseCommand):
    help = "Genera (o deshace) un historial de demostracion para los graficos. Solo local."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Generar el historial.")
        parser.add_argument("--undo", action="store_true", help="Deshacer el historial de demostracion.")

    def handle(self, *args, **opts):
        if not settings.DEBUG:
            raise CommandError("Solo se puede usar en local (DEBUG=True).")
        if opts["undo"]:
            return self._undo()
        fund = Fund.objects.order_by("id").first()
        if fund is None:
            raise CommandError("No hay ningun fondo.")
        if BACKUP.exists():
            raise CommandError(f"Ya hay un historial de demostracion aplicado ({BACKUP}). Usa --undo primero.")
        real = fund.valores_diarios.order_by("-fecha").first()
        if real is None:
            raise CommandError("El fondo no tiene ninguna valoracion real.")
        if fund.valores_diarios.filter(fecha__lt=real.fecha).exists():
            raise CommandError("El fondo ya tiene historial anterior a hoy: no se toca.")
        imported = list(InvestorFundTransaction.objects.filter(fund=fund, reference=IMPORT_REF))
        if not imported:
            raise CommandError("No hay saldos importados que fechar.")

        end_nav = float(real.nav)
        start_nav = end_nav / (1 + YEAR_RETURN)
        start_day = real.fecha - timedelta(days=DAYS)
        path = self._path(start_day, real.fecha, start_nav, end_nav)

        self.stdout.write(f"Fondo: {fund.name} · valor real de hoy {end_nav:.4f} el {real.fecha:%d/%m/%Y}")
        self.stdout.write(f"Simulado: {len(path)} valores desde {start_day:%d/%m/%Y} (inicio {start_nav:.4f}),"
                          f" minimo {min(n for _, n in path):.4f}, maximo {max(n for _, n in path):.4f}")
        self.stdout.write(f"Saldos importados a fechar: {len(imported)}")
        if not opts["apply"]:
            self.stdout.write(self.style.WARNING("Simulacion: no se ha cambiado nada. Usa --apply."))
            return

        BACKUP.parent.mkdir(exist_ok=True)
        start_dt = timezone.make_aware(datetime.combine(start_day, time(12)))
        nav0 = Decimal(f"{start_nav:.6f}")
        with transaction.atomic():
            backup = {"fund": fund.pk, "real_date": real.fecha.isoformat(), "transactions": []}
            for tx in imported:
                backup["transactions"].append({"id": tx.pk, "created_at": tx.created_at.isoformat(),
                                               "nav_price": str(tx.nav_price), "amount": str(tx.amount)})
                InvestorFundTransaction.objects.filter(pk=tx.pk).update(
                    created_at=start_dt, nav_price=nav0, amount=(tx.participations * nav0).quantize(Decimal("0.0001")))
            for day, nav in path[:-1]:  # el ultimo es la valoracion real de hoy, que no se toca
                v = ValorDiarioFondo(fund=fund, fecha=day, capital_binance=Decimal("0"),
                                     capital_interactive_broker=Decimal("0"))
                v.save()  # calcula participaciones a esa fecha
                v.capital_interactive_broker = (Decimal(f"{nav:.6f}") * v.participaciones).quantize(Decimal("0.000001"))
                v.save()
            BACKUP.write_text(json.dumps(backup, indent=2))
        self.stdout.write(self.style.SUCCESS(f"Historial de demostracion creado. Para deshacerlo: demo_history --undo"))

    @staticmethod
    def _path(start, end, start_nav, end_nav):
        """Paseo aleatorio (dias laborables) corregido para empezar y acabar en los valores dados."""
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        days = [d for d in days if d.weekday() < 5 or d == end]
        rnd = random.Random(SEED)
        logs = [0.0]
        for _ in days[1:]:
            logs.append(logs[-1] + rnd.gauss(0, DAILY_VOL))
        target = math.log(end_nav / start_nav)
        n = len(days) - 1
        return [(d, start_nav * math.exp(logs[i] + (target - logs[-1]) * i / n)) for i, d in enumerate(days)]

    def _undo(self):
        if not BACKUP.exists():
            raise CommandError("No hay ningun historial de demostracion aplicado.")
        data = json.loads(BACKUP.read_text())
        real_date = datetime.fromisoformat(data["real_date"]).date()
        with transaction.atomic():
            deleted, _ = ValorDiarioFondo.objects.filter(fund_id=data["fund"], fecha__lt=real_date).delete()
            for row in data["transactions"]:
                InvestorFundTransaction.objects.filter(pk=row["id"]).update(
                    created_at=datetime.fromisoformat(row["created_at"]),
                    nav_price=Decimal(row["nav_price"]), amount=Decimal(row["amount"]))
        BACKUP.unlink()
        self.stdout.write(self.style.SUCCESS(f"Deshecho: {deleted} valores de demostracion borrados y saldos restaurados."))
