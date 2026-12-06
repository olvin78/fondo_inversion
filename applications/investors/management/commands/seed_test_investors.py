"""
Crea inversores de prueba con su usuario, perfil y posicion en un fondo.

Pensado para entornos locales de desarrollo. El comando es idempotente:
volver a ejecutarlo actualiza perfiles y no duplica transacciones.

    python manage.py seed_test_investors
    python manage.py seed_test_investors --count 15 --nav 130
    python manage.py seed_test_investors --reset      # borra los sembrados y vuelve a crear
    python manage.py seed_test_investors --no-nav     # no toca la valoracion del dia

Por defecto usa el primer fondo abierto y fija el NAV del dia para que las
posiciones tengan valor y P&L visibles en el panel del gestor.
"""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from applications.funds.models import Fund, ValorDiarioFondo
from applications.investors.models import Investor, InvestorFundTransaction
from core.utils.decimal import round4

User = get_user_model()

ZERO = Decimal("0.0000")

# Perfil base que se repite si se piden mas inversores que nombres.
PROFILES = [
    ("Lucía", "Fernández", "Madrid", "28001", "Calle Mayor 12"),
    ("Javier", "Moreno", "Barcelona", "08001", "Avenida Diagonal 88"),
    ("Carmen", "Ruiz", "Valencia", "46001", "Plaza del Ayuntamiento 3"),
    ("Pablo", "Santos", "Sevilla", "41001", "Calle Sierpes 45"),
    ("Marta", "García", "Bilbao", "48001", "Gran Vía 7"),
    ("Diego", "López", "Málaga", "29001", "Paseo del Mar 21"),
    ("Elena", "Pérez", "Zaragoza", "50001", "Calle Alfonso 9"),
    ("Álvaro", "Gómez", "Murcia", "30001", "Avenida Libertad 34"),
    ("Sara", "Navarro", "Alicante", "03001", "Calle Luchana 18"),
    ("Hugo", "Martín", "Valladolid", "47001", "Calle Santiago 5"),
]

RISK_LEVELS = ("LOW", "MEDIUM", "HIGH")


class Command(BaseCommand):
    help = "Crea inversores de prueba (usuario + perfil + posicion) para desarrollo."

    def add_arguments(self, parser):
        parser.add_argument(
            "--count",
            type=int,
            default=8,
            help="Numero de inversores a crear (default: 8).",
        )
        parser.add_argument(
            "--fund",
            type=int,
            default=None,
            help="ID del fondo donde abrir posiciones (default: primer fondo abierto).",
        )
        parser.add_argument(
            "--prefix",
            default="test_inv",
            help="Prefijo de los usuarios de prueba (default: test_inv).",
        )
        parser.add_argument(
            "--password",
            default="test1234",
            help="Contrasena para los usuarios nuevos (default: test1234).",
        )
        parser.add_argument(
            "--nav",
            type=Decimal,
            default=Decimal("125.0000"),
            help="NAV del dia a fijar para la valoracion (default: 125).",
        )
        parser.add_argument(
            "--no-nav",
            action="store_true",
            default=False,
            help="No crea/actualiza la valoracion del dia.",
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            default=False,
            help="Elimina los inversores sembrados con el prefijo antes de crear.",
        )

    def handle(self, *args, **options):
        count = options["count"]
        prefix = options["prefix"].strip()
        password = options["password"]

        if count < 0:
            raise CommandError("--count no puede ser negativo.")
        if count == 0 and not options["reset"]:
            raise CommandError("Usa --reset --count 0 para eliminar los datos de prueba.")
        if not prefix:
            raise CommandError("--prefix no puede estar vacio.")

        fund = self._resolve_fund(options["fund"]) if count > 0 else None

        with transaction.atomic():
            if options["reset"]:
                self._reset(prefix)

            created = 0
            existing = 0
            for index in range(count):
                _, was_created = self._seed_investor(
                    index=index,
                    prefix=prefix,
                    password=password,
                    fund=fund,
                    nav=options["nav"],
                )
                if was_created:
                    created += 1
                else:
                    existing += 1

            if count > 0 and not options["no_nav"]:
                self._set_daily_nav(fund, options["nav"])

        if count == 0:
            self.stdout.write(self.style.SUCCESS("Datos de prueba eliminados."))
            return

        self._print_summary(
            fund, prefix, password, created, existing, options["nav"], options["no_nav"]
        )

    # ------------------------------------------------------------------ helpers

    def _resolve_fund(self, fund_id):
        if fund_id is not None:
            fund = Fund.objects.filter(pk=fund_id).first()
            if not fund:
                raise CommandError(f"No existe el fondo con ID {fund_id}.")
        else:
            fund = Fund.objects.filter(is_open=True).order_by("id").first()
            if not fund:
                fund = Fund.objects.order_by("id").first()
        if not fund:
            raise CommandError("No hay ningun fondo. Crea un fondo antes de sembrar inversores.")
        if not fund.is_open:
            raise CommandError(f"El fondo '{fund.name}' esta cerrado y no admite aportaciones.")
        return fund

    def _reset(self, prefix):
        users = User.objects.filter(username__startswith=f"{prefix}_")
        fund_ids = set(
            InvestorFundTransaction.objects.filter(investor__user__in=users)
            .values_list("fund_id", flat=True)
        )
        removed = users.count()
        users.delete()

        for fund in Fund.objects.filter(id__in=fund_ids):
            total = (
                fund.investors.aggregate(total=Sum("participations"))["total"]
                or ZERO
            )
            Fund.objects.filter(pk=fund.pk).update(participations=round4(total))

            # Si el fondo queda sin posiciones, recalcula la valoracion de hoy
            # para no dejar un NAV huerfano apuntando a participaciones borradas.
            if total == 0:
                for valor in ValorDiarioFondo.objects.filter(
                    fund=fund, fecha=timezone.localdate()
                ):
                    valor.save()

        self.stdout.write(
            self.style.WARNING(f"Reset: {removed} usuario(s) de prueba eliminado(s).")
        )

    def _seed_investor(self, index, prefix, password, fund, nav):
        name, surname, city, postal_code, address = PROFILES[index % len(PROFILES)]
        username = f"{prefix}_{index + 1:02d}"
        email = f"{username}@example.com"

        user, created = User.objects.get_or_create(
            username=username,
            defaults={
                "first_name": name,
                "last_name": surname,
                "email": email,
            },
        )
        if created:
            user.set_password(password)
            user.save(update_fields=["password"])
        elif not user.has_usable_password():
            user.set_password(password)
            user.save(update_fields=["password"])

        document_id = f"TEST{100000 + index:06d}"
        investor, _ = Investor.objects.get_or_create(
            user=user,
            defaults={
                "document_id": document_id,
                "phone": f"+34 6{index:02d} {100 + index:03d} {200 + index:03d}",
                "birth_date": date(1970, 1, 1) + timedelta(days=index * 937),
                "address": address,
                "city": city,
                "postal_code": postal_code,
                "country": "España",
                "risk_level": RISK_LEVELS[index % len(RISK_LEVELS)],
            },
        )

        reference = f"SEED-{username}-F{fund.id}"
        already_seeded = InvestorFundTransaction.objects.filter(
            investor=investor,
            fund=fund,
            reference=reference,
        ).exists()

        if not already_seeded:
            participations = Decimal("500") + Decimal(index * 137)
            # Precio de entrada alrededor del NAV actual: mezcla de ganancias y perdidas.
            entry_factor = Decimal("0.85") + Decimal(index % 4) * Decimal("0.08")
            entry_nav = round4(nav * entry_factor)
            InvestorFundTransaction.objects.create(
                investor=investor,
                fund=fund,
                transaction_type=InvestorFundTransaction.BUY,
                participations=participations,
                nav_price=entry_nav,
                reference=reference,
            )

        return investor, created

    def _set_daily_nav(self, fund, nav):
        if nav <= 0:
            return

        total = fund.total_participations
        if total <= 0:
            return

        capital_total = round4(nav * total)
        today = timezone.localdate()

        # No usar update_or_create: en Django 4.2 solo persiste los campos de
        # defaults (update_fields) y dejaria fuera valor_total/participaciones/nav,
        # que ValorDiarioFondo calcula dentro de save().
        valor = ValorDiarioFondo.objects.filter(fund=fund, fecha=today).first()
        if valor is None:
            valor = ValorDiarioFondo(fund=fund, fecha=today)
        valor.capital_interactive_broker = round4(capital_total * Decimal("0.6"))
        valor.capital_binance = round4(capital_total * Decimal("0.4"))
        valor.save()

    def _print_summary(self, fund, prefix, password, created, existing, nav, no_nav):
        total_parts = fund.total_participations
        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING("Inversores de prueba"))
        self.stdout.write(
            f"Fondo: {fund.name} (ID {fund.id}) | "
            f"Creados: {created} | Ya existentes: {existing}"
        )
        self.stdout.write("")

        rows = (
            InvestorFundTransaction.objects.filter(
                investor__user__username__startswith=f"{prefix}_",
                fund=fund,
            )
            .values("investor__user__username", "investor__client_code")
            .annotate(parts=Sum("participations"), amount=Sum("amount"))
            .order_by("investor__user__username")
        )

        current_nav = nav if not no_nav else (fund.current_nav() or ZERO)
        for row in rows:
            parts = row["parts"] or ZERO
            amount = row["amount"] or ZERO
            value = round4(parts * current_nav)
            pnl = round4(value - amount)
            self.stdout.write(
                f"  {row['investor__user__username']:<16} "
                f"{row['investor__client_code'] or '-':<10} "
                f"{parts:>12} part. | aportado {amount:>14} | "
                f"valor {value:>14} | P&L {pnl:>12}"
            )

        self.stdout.write("")
        self.stdout.write(f"Participaciones totales del fondo: {total_parts}")
        if not no_nav:
            self.stdout.write(f"NAV del dia fijado en: {nav}")
        self.stdout.write(
            self.style.SUCCESS(
                f"Listo. Usuarios: {prefix}_01 ... {prefix}_{max(created + existing, 1):02d} "
                f"| Contraseña: {password}"
            )
        )
