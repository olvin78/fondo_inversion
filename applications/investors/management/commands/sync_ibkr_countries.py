"""
Rellena el pais de cada activo a partir del extracto Flex de Interactive Brokers.

IBKR no ofrece una API de mapas: lo que si trae el informe Flex es el ISIN de
cada posicion. El prefijo del ISIN (dos letras) es el pais del emisor; en los
ADRs el ISIN es de EE. UU., asi que aqui se corrige con una tabla propia.

Uso:
    python manage.py sync_ibkr_countries                        # simula
    python manage.py sync_ibkr_countries --apply                # guarda
    python manage.py sync_ibkr_countries --file .local/ibkr/latest.xml --apply

Solo rellena productos que aun no tienen pais; nunca lo sobrescribe.
"""
import xml.etree.ElementTree as ET
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from applications.products.models import Country, Product, Region

# ADRs cuyo ISIN es de EE. UU. pero la empresa cotiza en otro pais.
ADR_COUNTRY = {
    "SAP": "DE",     # SAP SE (Alemania)
    "GMAB": "DK",    # Genmab A/S (Dinamarca)
    "EVVTY": "SE",   # Evolution AB (Suecia)
}

# Datos minimos para crear los paises que falten.
COUNTRY_INFO = {
    "ES": ("España", "EUR", "Europe"),
    "US": ("Estados Unidos", "USD", "North America"),
    "DE": ("Alemania", "EUR", "Europe"),
    "FR": ("Francia", "EUR", "Europe"),
    "IE": ("Irlanda", "EUR", "Europe"),
    "GB": ("Reino Unido", "GBP", "Europe"),
    "NL": ("Países Bajos", "EUR", "Europe"),
    "CH": ("Suiza", "CHF", "Europe"),
    "DK": ("Dinamarca", "DKK", "Europe"),
    "SE": ("Suecia", "SEK", "Europe"),
    "NO": ("Noruega", "NOK", "Europe"),
    "IT": ("Italia", "EUR", "Europe"),
    "PT": ("Portugal", "EUR", "Europe"),
    "BE": ("Bélgica", "EUR", "Europe"),
    "FI": ("Finlandia", "EUR", "Europe"),
    "JP": ("Japón", "JPY", "Asia Pacific"),
    "CN": ("China", "CNY", "Asia Pacific"),
    "HK": ("Hong Kong", "HKD", "Asia Pacific"),
    "IN": ("India", "INR", "Asia Pacific"),
    "AU": ("Australia", "AUD", "Asia Pacific"),
    "CA": ("Canadá", "CAD", "North America"),
    "BR": ("Brasil", "BRL", "Latin America"),
    "MX": ("México", "MXN", "Latin America"),
}


def _country_iso(symbol, isin):
    symbol = (symbol or "").upper()
    if symbol in ADR_COUNTRY:
        return ADR_COUNTRY[symbol]
    if isin and len(isin) >= 2 and isin[:2].isalpha():
        return isin[:2].upper()
    return None


def _read_positions(path):
    root = ET.fromstring(path.read_bytes())
    rows = []
    for row in root.iter("OpenPosition"):
        rows.append({
            "symbol": (row.attrib.get("symbol") or "").strip(),
            "isin": (row.attrib.get("isin") or "").strip(),
            "description": (row.attrib.get("description") or "").strip(),
        })
    return rows


class Command(BaseCommand):
    help = "Rellena el pais de los activos usando el ISIN del extracto Flex de IBKR."

    def add_arguments(self, parser):
        parser.add_argument(
            "--file",
            default=str(Path(".local") / "ibkr" / "latest.xml"),
            help="Informe Flex a leer (por defecto .local/ibkr/latest.xml).",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Guarda los cambios. Sin esta opcion solo muestra el plan.",
        )

    def handle(self, *args, **opts):
        path = Path(settings.BASE_DIR) / opts["file"] if not Path(opts["file"]).is_absolute() else Path(opts["file"])
        if not path.is_file():
            raise CommandError(f"No existe el informe IBKR: {path}")

        try:
            rows = _read_positions(path)
        except ET.ParseError:
            raise CommandError("El informe IBKR no es un XML valido.") from None
        if not rows:
            raise CommandError("El informe no contiene posiciones abiertas.")

        products = {p.ticker.upper(): p for p in Product.objects.exclude(ticker__isnull=True).exclude(ticker="")}
        pending = []
        missing = []
        for row in rows:
            symbol = row["symbol"].upper()
            product = products.get(symbol)
            if product is None and symbol.endswith("L"):
                # IBKR anade el sufijo de la plaza (AUTOl = Auto Trader en Londres).
                product = products.get(symbol[:-1])
            if product is None:
                missing.append(row["symbol"])
                continue
            iso = _country_iso(row["symbol"], row["isin"])
            if not iso:
                missing.append(row["symbol"])
                continue
            pending.append((product, iso, row["isin"]))

        self.stdout.write(self.style.MIGRATE_HEADING("Plan"))
        for product, iso, isin in pending:
            actual = product.country.iso_code if product.country_id else "—"
            self.stdout.write(
                f"  {product.ticker:<6} {product.name[:38]:<38} {actual:>2} → {iso}"
                f"{'' if product.country_id else '  (se rellena)'}"
            )
        if missing:
            self.stdout.write(self.style.WARNING(
                f"  Sin correspondencia o sin ISIN: {', '.join(sorted(set(missing)))}"
            ))

        if not opts["apply"]:
            self.stdout.write("")
            self.stdout.write(self.style.WARNING("Simulacion: no se ha cambiado nada. Usa --apply."))
            return

        regions = {r.name: r for r in Region.objects.all()}
        created = 0
        updated = 0
        with transaction.atomic():
            for product, iso, isin in pending:
                country = Country.objects.filter(iso_code=iso).first()
                if country is None:
                    info = COUNTRY_INFO.get(iso)
                    if info is None:
                        self.stdout.write(self.style.WARNING(f"  Pais {iso} sin datos; se omite {product.ticker}."))
                        continue
                    name, currency, region_name = info
                    country = Country.objects.create(
                        iso_code=iso, name=name, currency=currency, region=regions.get(region_name)
                    )
                    created += 1
                fields = {}
                if product.country_id is None:
                    fields["country"] = country
                if isin and not product.isin:
                    fields["isin"] = isin
                if fields:
                    Product.objects.filter(pk=product.pk).update(**fields)
                    updated += 1

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(
            f"Listo: {updated} activos actualizados, {created} paises creados."
        ))
