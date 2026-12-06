"""Serie histórica de rentabilidad de IBKR, separada del NAV del fondo."""
import json
import logging
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)


def historical_performance(fund):
    """Lee la serie local procedente del informe PortfolioAnalyst."""
    path = Path(settings.BASE_DIR) / ".local" / "ibkr_performance.json"
    if not fund or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["fund_id"] != fund.pk:
            return None
        rows = data["monthly"]
        if not isinstance(rows, list) or not rows:
            raise ValueError("Serie mensual vacía")
        for row in rows:
            if not isinstance(row["date"], str):
                raise ValueError("Fecha inválida")
            for key in ("account", "spxtr", "efa", "vt"):
                if not isinstance(row[key], (int, float)):
                    raise ValueError("Rentabilidad inválida")
        return data
    except (OSError, ValueError, KeyError, TypeError):
        logger.exception("No se pudo leer el histórico local de IBKR")
        return None
