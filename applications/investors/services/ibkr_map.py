"""Posiciones largas del último extracto Flex, sin modificar la cartera contable."""
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from django.conf import settings

from .ibkr_geography import COUNTRY_INFO, country_iso
from .ibkr_snapshots import parse_flex_statement

logger = logging.getLogger(__name__)


def parse_map_snapshot(content):
    statement = parse_flex_statement(content)
    date = datetime.strptime(statement.attrib["toDate"], "%Y%m%d").date()
    account = statement.find("./AccountInformation")
    currency = account.attrib.get("currency", "") if account is not None else ""
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("No consta la divisa base del extracto")
    section = statement.find("./OpenPositions")
    if section is None:
        raise ValueError("El extracto no incluye posiciones")
    rows = section.findall("./OpenPosition")
    if any(row.get("levelOfDetail") == "SUMMARY" for row in rows):
        rows = [row for row in rows if row.get("levelOfDetail") == "SUMMARY"]

    positions = {}
    for row in rows:
        quantity = Decimal(row.attrib["position"])
        if not quantity.is_finite():
            raise ValueError("Cantidad de posición inválida")
        if quantity <= 0:
            continue
        fx = Decimal(row.attrib["fxRateToBase"])
        amount = Decimal(row.attrib["positionValue"]) * fx
        if not fx.is_finite() or fx <= 0 or not amount.is_finite() or amount < 0:
            raise ValueError("Valor de mercado inválido")
        ticker = row.attrib["symbol"].strip()
        isin = row.get("isin", "").strip()
        key = row.get("conid") or f"{ticker}:{isin}:{row.attrib['currency']}"
        iso = country_iso(ticker, isin) or ""
        position = positions.setdefault(key, {
            "id": f"ibkr-{key}",
            "name": row.get("description", "").strip() or ticker,
            "ticker": ticker,
            "country": COUNTRY_INFO.get(iso, (iso,))[0],
            "country_iso": iso,
            "asset_class": "Activo cotizado",
            "currency": currency,
            "quantity": Decimal(0),
            "amount": Decimal(0),
            "lat": None,
            "lng": None,
        })
        position["quantity"] += quantity
        position["amount"] += amount
    return {"date": date, "positions": list(positions.values()), "currency": currency}


def latest_map_snapshot():
    path = Path(settings.BASE_DIR) / ".local" / "ibkr" / "latest.xml"
    try:
        return parse_map_snapshot(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ET.ParseError, KeyError, ValueError, ArithmeticError):
        logger.warning("Se ha omitido un extracto Flex inválido para el mapa")
        return None
