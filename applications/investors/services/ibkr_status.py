"""Estado local de la descarga de IBKR; nunca incluye credenciales."""
import json
import os
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.utils import timezone


def _directory():
    return Path(settings.BASE_DIR) / ".local" / "ibkr"


def write_status(state):
    directory = _directory()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as out:
        temp = Path(out.name)
        try:
            os.fchmod(out.fileno(), 0o600)
            json.dump({"state": state, "at": timezone.now().isoformat()}, out)
        except Exception:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, directory / "status.json")
    finally:
        temp.unlink(missing_ok=True)


def read_status():
    directory = _directory()
    result = {"state": "unknown", "downloaded_at": None, "report_date": None, "attempt_at": None}
    try:
        status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
        if status.get("state") in {"success", "retry", "failure"}:
            result["state"] = status["state"]
            result["attempt_at"] = datetime.fromisoformat(status["at"])
    except (OSError, ValueError, TypeError, KeyError):
        pass
    path = directory / "latest.xml"
    try:
        statement = ET.parse(path).getroot().find(".//FlexStatement")
        if statement is not None:
            result["downloaded_at"] = datetime.fromtimestamp(path.stat().st_mtime, tz=dt_timezone.utc)
            result["report_date"] = datetime.strptime(statement.get("toDate"), "%Y%m%d").date()
            if result["state"] == "unknown":
                result["state"] = "previous"
    except (OSError, ET.ParseError, TypeError, ValueError):
        pass
    return result
