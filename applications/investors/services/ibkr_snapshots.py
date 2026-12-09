"""Lectura de informes diarios IBKR sin alterar las valoraciones del fondo."""
import logging
import xml.etree.ElementTree as ET
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)


def parse_flex_statement(content):
    root = ET.fromstring(content)
    if root.tag != "FlexQueryResponse":
        raise ValueError("Informe IBKR inválido")
    statements = root.findall("./FlexStatements/FlexStatement")
    if len(statements) != 1:
        raise ValueError("Se esperaba una sola cuenta")
    return statements[0]


def parse_snapshot(content):
    statement = parse_flex_statement(content)
    date = datetime.strptime(statement.attrib["toDate"], "%Y%m%d").date()
    summaries = statement.findall("./EquitySummaryInBase/EquitySummaryByReportDateInBase")
    if not summaries:
        raise ValueError("Informe sin resumen de patrimonio")
    total = Decimal(summaries[-1].attrib["total"])
    if not total.is_finite() or total < 0:
        raise ValueError("Patrimonio inválido")
    positions = []
    for row in statement.findall("./OpenPositions/OpenPosition"):
        value = Decimal(row.attrib["positionValue"]) * Decimal(row.attrib["fxRateToBase"])
        if not value.is_finite():
            raise ValueError("Valor de posición inválido")
        positions.append({"symbol": row.attrib["symbol"], "value": float(value)})
    positions.sort(key=lambda row: row["value"], reverse=True)
    return {"date": date.isoformat(), "total": float(total), "positions": positions}


def dashboard_snapshots():
    directory = Path(settings.BASE_DIR) / ".local" / "ibkr"
    snapshots = {}
    paths = sorted((directory / "history").glob("*.xml"))
    paths.append(directory / "latest.xml")
    for path in paths:
        if not path.is_file():
            continue
        try:
            snapshot = parse_snapshot(path.read_bytes())
            snapshots[snapshot["date"]] = snapshot
        except (OSError, ET.ParseError, KeyError, ValueError, InvalidOperation):
            logger.warning("Se ha omitido un informe IBKR inválido")
    ordered = [snapshots[key] for key in sorted(snapshots)]
    return {"series": [{"date": s["date"], "total": s["total"]} for s in ordered],
            "latest": ordered[-1] if ordered else None}
