"""Siembra el catalogo de activos y las posiciones desde un extracto Flex de IBKR.

Solo crea/actualiza datos de catalogo (divisas, regiones, paises, clases,
sectores, productos), las posiciones de cartera del fondo y un precio por
activo con la fecha del extracto. NO toca valoraciones, participaciones,
inversores ni movimientos economicos.

Uso:
    python manage.py seed_catalog_from_ibkr --file .local/ibkr/latest.xml
    python manage.py seed_catalog_from_ibkr --file .local/ibkr/latest.xml --apply
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from applications.funds.models import Fund, FundPosition
from applications.investors.services.ibkr_geography import COUNTRY_INFO, country_iso
from applications.investors.services.ibkr_snapshots import parse_flex_statement
from applications.products.models import (
    AssetClass, Country, Currency, Product, ProductPrice, Region, Sector,
)
from core.utils.decimal import round4

# Nombre comercial legible por ticker (el extracto trae descripciones abreviadas).
NAMES = {
    "ADBE": "Adobe Inc",
    "AUTO": "Auto Trader Group PLC",
    "BMY": "Bristol-Myers Squibb Co",
    "DBX": "Dropbox Inc Class A",
    "EGLN": "iShares Physical Gold ETC",
    "EVVTY": "Evolution AB (ADR)",
    "GDDY": "GoDaddy Inc Class A",
    "GMAB": "Genmab A/S (ADR)",
    "IPN": "Ipsen SA",
    "IWDA": "iShares Core MSCI World UCITS ETF",
    "JPM": "JPMorgan Chase & Co",
    "MRK": "Merck & Co Inc",
    "MSFT": "Microsoft Corp",
    "NVDA": "NVIDIA Corp",
    "SAP": "SAP SE (ADR)",
    "VWCE": "Vanguard FTSE All-World UCITS ETF",
}

# Clase de activo por ticker; el resto de acciones cotizadas va a EQUITY.
ASSET_CLASSES = {
    "EGLN": "COMMODITIES",
    "IWDA": "FUNDS",
    "VWCE": "FUNDS",
}

# Sector por ticker (los ETFs/ETC se quedan sin sector).
SECTORS = {
    "ADBE": "TECHNOLOGY",
    "AUTO": "COMMUNICATION",
    "BMY": "HEALTHCARE",
    "DBX": "TECHNOLOGY",
    "EVVTY": "CONSUMER",
    "GDDY": "TECHNOLOGY",
    "GMAB": "HEALTHCARE",
    "IPN": "HEALTHCARE",
    "JPM": "FINANCIALS",
    "MRK": "HEALTHCARE",
    "MSFT": "TECHNOLOGY",
    "NVDA": "TECHNOLOGY",
    "SAP": "TECHNOLOGY",
}

CURRENCIES = {
    "EUR": ("Euro", "€"),
    "USD": ("Dólar estadounidense", "$"),
    "GBP": ("Libra esterlina", "£"),
}

REGIONS = {
    "EU": "Europa",
    "NA": "Norteamérica",
}

COUNTRY_REGION = {"US": "NA"}

ASSET_CLASS_NAMES = {
    "EQUITY": "Renta variable",
    "FUNDS": "Fondos y ETFs",
    "COMMODITIES": "Materias primas",
    "CASH": "Efectivo",
    "CRYPTO": "Criptoactivos",
}

SECTOR_NAMES = {
    "TECHNOLOGY": "Tecnología",
    "HEALTHCARE": "Salud",
    "FINANCIALS": "Finanzas",
    "CONSUMER": "Consumo discrecional",
    "COMMUNICATION": "Comunicación",
}


def clean_ticker(symbol):
    """IBKR marca las lineas en peniques con un sufijo 'l' (AUTOl)."""
    ticker = (symbol or "").strip()
    if len(ticker) > 1 and ticker.endswith("l") and ticker[:-1].isupper():
        return ticker[:-1]
    return ticker


class Command(BaseCommand):
    help = "Crea catalogo y posiciones de cartera a partir de un extracto Flex de IBKR."

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="Ruta al XML Flex de IBKR.")
        parser.add_argument("--fund", default="fondo-capital", help="Slug del fondo destino.")
        parser.add_argument("--apply", action="store_true", help="Aplica los cambios.")

    def handle(self, *args, **opts):
        try:
            content = open(opts["file"], "rb").read()
        except OSError as exc:
            raise CommandError(f"No se pudo leer {opts['file']}: {exc}")

        try:
            statement = parse_flex_statement(content)
        except Exception as exc:  # noqa: BLE001 - el parser lanza varios tipos
            raise CommandError(f"Extracto no valido: {exc}")

        fund = Fund.objects.filter(slug=opts["fund"]).first()
        if not fund:
            raise CommandError(f"No existe el fondo con slug {opts['fund']}.")

        try:
            date = datetime.strptime(statement.attrib["toDate"], "%Y%m%d").date()
        except (KeyError, ValueError):
            raise CommandError("El extracto no incluye una fecha toDate valida.")

        rows = self._rows(statement)
        if not rows:
            raise CommandError("El extracto no incluye posiciones abiertas.")

        unknown = sorted({row["currency"] for row in rows} - set(CURRENCIES))
        if unknown:
            raise CommandError(f"Divisas sin configurar: {', '.join(unknown)}")

        if not opts["apply"]:
            self.stdout.write(f"Plan para {fund.name} a {date} ({len(rows)} posiciones):")
            for row in rows:
                self.stdout.write(
                    f"  {row['ticker']:6s} {row['name'][:38]:38s} "
                    f"{row['class']:11s} {row['currency']} {row['quantity']:>10} @ {row['avg_price']}"
                )
            self.stdout.write(self.style.WARNING("Simulacion. Usa --apply para guardar."))
            return

        with transaction.atomic():
            currencies = self._ensure_currencies()
            regions = self._ensure_regions()
            countries = {}
            sectors = self._ensure_sectors()
            classes = self._ensure_asset_classes()
            for row in rows:
                if row["country_iso"] and row["country_iso"] not in countries:
                    countries[row["country_iso"]] = self._ensure_country(
                        row["country_iso"], regions
                    )
                product = self._upsert_product(
                    row, currencies, countries, sectors, classes
                )
                FundPosition.objects.update_or_create(
                    fund=fund,
                    product=product,
                    defaults={
                        "quantity": row["quantity"],
                        "avg_price": row["avg_price"],
                    },
                )
                ProductPrice.objects.filter(product=product, date__date=date).delete()
                ProductPrice.objects.create(
                    product=product, price=row["price"], date=statement_date(date)
                )

        self.stdout.write(self.style.SUCCESS(
            f"Catalogo sembrado: {len(rows)} activos y posiciones para {fund.name} ({date})."
        ))

    def _rows(self, statement):
        section = statement.find("./OpenPositions")
        if section is None:
            return []
        rows = []
        for node in section.findall("./OpenPosition"):
            attrs = node.attrib
            if attrs.get("levelOfDetail") == "SUMMARY":
                continue
            try:
                quantity = Decimal(attrs["position"])
                avg_price = Decimal(attrs["costBasisPrice"])
                price = Decimal(attrs["markPrice"])
            except (KeyError, InvalidOperation):
                continue
            if quantity <= 0:
                continue
            ticker = clean_ticker(attrs.get("symbol"))
            if not ticker:
                continue
            iso = country_iso(ticker, attrs.get("isin", "")) or ""
            rows.append({
                "ticker": ticker,
                "name": NAMES.get(ticker) or (attrs.get("description", "").strip().title() or ticker),
                "isin": attrs.get("isin", "").strip()[:12] or None,
                "currency": attrs.get("currency", "").strip()[:10],
                "quantity": round4(quantity),
                "avg_price": round4(avg_price),
                "price": round4(price),
                "class": ASSET_CLASSES.get(ticker, "EQUITY"),
                "sector": SECTORS.get(ticker),
                "country_iso": iso,
                "country_name": COUNTRY_INFO.get(iso, (iso,))[0],
            })
        return rows

    def _ensure_currencies(self):
        result = {}
        for code, (name, symbol) in CURRENCIES.items():
            result[code], _ = Currency.objects.update_or_create(
                code=code, defaults={"name": name, "symbol": symbol}
            )
        return result

    def _ensure_regions(self):
        result = {}
        for code, name in REGIONS.items():
            result[code], _ = Region.objects.update_or_create(
                code=code, defaults={"name": name}
            )
        return result

    def _ensure_country(self, iso, regions):
        name = COUNTRY_INFO.get(iso, (iso,))[0]
        region = (regions.get(COUNTRY_REGION.get(iso, "EU"))
                  or regions.get("EU"))
        currency = {"US": "USD", "GB": "GBP"}.get(iso, "EUR")
        country, _ = Country.objects.update_or_create(
            iso_code=iso,
            defaults={"name": name, "region": region, "currency": currency, "is_active": True},
        )
        return country

    def _ensure_sectors(self):
        result = {}
        for code, name in SECTOR_NAMES.items():
            result[code], _ = Sector.objects.update_or_create(
                code=code, defaults={"name": name}
            )
        return result

    def _ensure_asset_classes(self):
        result = {}
        for code, name in ASSET_CLASS_NAMES.items():
            result[code], _ = AssetClass.objects.update_or_create(
                code=code, defaults={"name": name, "is_active": True}
            )
        return result

    def _upsert_product(self, row, currencies, countries, sectors, classes):
        product = None
        if row["isin"]:
            product = Product.objects.filter(isin=row["isin"]).first()
        if product is None:
            product = Product.objects.filter(ticker__iexact=row["ticker"]).first()
        if product is None:
            product = Product(ticker=row["ticker"])

        product.name = row["name"]
        product.ticker = row["ticker"]
        product.isin = row["isin"]
        product.currency = currencies[row["currency"]]
        product.asset_class = classes[row["class"]]
        product.country = countries.get(row["country_iso"])
        product.sector = sectors.get(row["sector"])
        product.is_active = True
        product.save()
        return product


def statement_date(date):
    """Medianoche local para que filter(date__date=...) sea estable."""
    return timezone.make_aware(datetime.combine(date, datetime.min.time()))
