"""
Carga el historico real del fondo (valoraciones, movimientos de inversores,
diversificacion y niveles de riesgo) desde un JSON local.

Uso:
    python manage.py load_real_history --file .local/real_history_2026-12-06.json
    python manage.py load_real_history --file .local/real_history_2026-12-06.json --apply

Con --apply:
- Sustituye los movimientos y posiciones de inversor del fondo por los del JSON.
- Sustituye las valoraciones ANTERIORES a hoy por las del JSON (conserva la de hoy).
- Crea/actualiza los bloques de diversificacion.
- Crea los niveles de riesgo que falten.

No toca usuarios, fichas de inversor, configuracion del fondo ni la valoracion de hoy.
"""
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from applications.funds.models import (
    Fund,
    FundDiversification,
    FundRiskLevel,
    ValorDiarioFondo,
)
from applications.investors.models import Investor, InvestorFund, InvestorFundTransaction

User = get_user_model()
ZERO = Decimal("0.0000")


class Command(BaseCommand):
    help = "Carga el historico real del fondo desde un JSON local."

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="Ruta al JSON con el historico.")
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

        today = timezone.localdate()
        valuations = sorted(data["valuations"], key=lambda r: r["date"])
        transactions = sorted(data["transactions"], key=lambda r: r["date"])
        diversification = data.get("diversification", [])
        risk_levels = data.get("risk_levels", [])

        investors = {
            inv.user.username: inv
            for inv in Investor.objects.select_related("user")
        }
        for row in transactions:
            if row["username"] not in investors:
                raise CommandError(f"No existe la ficha de inversor para '{row['username']}'.")

        # ------------------------- plan -------------------------
        self.stdout.write(self.style.MIGRATE_HEADING("Plan"))
        self.stdout.write(f"  Fondo: {fund.pk} · {fund.name}")
        self.stdout.write(f"  Movimientos: {len(transactions)} (se sustituyen los actuales)")
        self.stdout.write(f"  Valoraciones historicas: {len(valuations)} (anteriores a {today})")
        for row in valuations:
            self.stdout.write(
                f"    - {row['date']}  {row['capital_interactive_broker']} + "
                f"{row['capital_binance']} · {row['participations']} part."
            )

        totals = {}
        for row in transactions:
            sign = -1 if row["type"] == InvestorFundTransaction.SELL else 1
            totals[row["username"]] = totals.get(row["username"], ZERO) + Decimal(row["participations"]) * sign
        for username, parts in sorted(totals.items(), key=lambda kv: kv[1], reverse=True):
            self.stdout.write(f"    - {username:<18} {parts:>12} part. (desde el historico)")

        self.stdout.write(f"  Diversificacion: {len(diversification)} bloques")
        self.stdout.write(f"  Niveles de riesgo: {len(risk_levels)}")

        if not opts["apply"]:
            self.stdout.write("")
            self.stdout.write(
                self.style.WARNING("Simulacion: no se ha cambiado nada. Usa --apply para aplicarlo.")
            )
            return

        admin_user = User.objects.filter(is_superuser=True).order_by("id").first()

        # ------------------------- apply -------------------------
        with transaction.atomic():
            # 1) Movimientos e inventario de participaciones.
            InvestorFundTransaction.objects.filter(fund=fund, reversal_of__isnull=False).delete()
            InvestorFundTransaction.objects.filter(fund=fund).delete()
            InvestorFund.objects.filter(fund=fund).delete()
            fund.participations = ZERO
            fund.save(update_fields=["participations"])

            for row in transactions:
                tx = InvestorFundTransaction.objects.create(
                    investor=investors[row["username"]],
                    fund=fund,
                    transaction_type=row["type"],
                    participations=Decimal(row["participations"]),
                    nav_price=Decimal(row["nav_price"]),
                    reference="Historico real",
                )
                created_at = timezone.make_aware(datetime.strptime(row["date"], "%Y-%m-%dT%H:%M:%S"))
                InvestorFundTransaction.objects.filter(pk=tx.pk).update(created_at=created_at)

            # El alta masiva reutiliza una instancia de Fund: recalcula el contador
            # oficial desde las transacciones para que no quede desfasado.
            fund.refresh_from_db()
            fund.participations = fund.total_participations
            fund.save(update_fields=["participations"])

            # 2) Valoraciones anteriores a hoy (la de hoy no se toca).
            ValorDiarioFondo.objects.filter(fund=fund, fecha__lt=today).delete()
            for row in valuations:
                fecha = datetime.strptime(row["date"], "%Y-%m-%d").date()
                if fecha >= today:
                    continue
                valor = ValorDiarioFondo(
                    fund=fund,
                    fecha=fecha,
                    capital_interactive_broker=Decimal(row["capital_interactive_broker"]),
                    capital_binance=Decimal(row["capital_binance"]),
                    participaciones=Decimal(row["participations"]),
                    creado_por=admin_user,
                )
                valor.save(keep_participations=True)
                if row.get("created_at"):
                    creado_en = timezone.make_aware(datetime.strptime(row["created_at"], "%Y-%m-%dT%H:%M:%S"))
                    ValorDiarioFondo.objects.filter(pk=valor.pk).update(creado_en=creado_en)

            # 3) Diversificacion.
            for row in diversification:
                FundDiversification.objects.update_or_create(
                    fund=fund,
                    product_type=row["product_type"],
                    defaults={
                        "name": row["name"],
                        "percentage": Decimal(row["percentage"]),
                        "color": row["color"],
                        "order": row["order"],
                        "is_active": True,
                    },
                )

            # 4) Niveles de riesgo de referencia.
            for row in risk_levels:
                FundRiskLevel.objects.get_or_create(
                    name=row["name"], defaults={"level": row["level"]}
                )

            # 5) Recalcular la valoracion de hoy con las participaciones restauradas.
            today_valor = fund.valores_diarios.filter(fecha=today).first()
            if today_valor:
                today_valor.save()

        fund.refresh_from_db()
        self.stdout.write("")
        self.stdout.write(
            self.style.SUCCESS(
                f"Historico cargado: {len(transactions)} movimientos · "
                f"{len(valuations)} valoraciones · {fund.total_participations} participaciones · "
                f"NAV actual {fund.nav_actual}"
            )
        )
