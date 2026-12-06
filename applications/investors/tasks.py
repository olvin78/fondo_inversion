"""Tareas de consulta de Interactive Brokers y publicación de avisos."""
import logging
import os
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import requests
from celery import Task, shared_task
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from applications.investors.services.annual_fee_notice import publish_annual_fee_notices
from applications.investors.services.ibkr_status import write_status
from applications.investors.services.ibkr_snapshots import parse_snapshot

logger = logging.getLogger(__name__)
BASE_URL = "https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService"


@shared_task(ignore_result=True)
def publish_annual_closing_notice():
    count = publish_annual_fee_notices()
    logger.info("Avisos de cierre anual publicados en el panel: %s", count)


class IBKRSyncTask(Task):
    def _record(self, state):
        try:
            write_status(state)
        except OSError:
            logger.exception("No se pudo guardar el estado de sincronización IBKR")

    def on_retry(self, exc, task_id, args, kwargs, einfo):
        # La primera fase correcta también usa retry para esperar el informe.
        if not (kwargs.get("reference") and not self.request.retries):
            self._record("retry")

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        self._record("failure")

    def on_success(self, retval, task_id, args, kwargs):
        self._record("success")


@shared_task(bind=True, base=IBKRSyncTask, max_retries=8, ignore_result=True)
def sync_ibkr_flex(self, reference=None):
    """Descarga el último extracto Flex a un archivo privado local.

    El resultado se conserva aparte: no actualiza valoraciones ni cartera.
    """
    key = os.environ.get("IBKR_FLEX_KEY")
    token_file = Path(settings.BASE_DIR) / ".local" / "ibkr" / "token.enc"
    try:
        token = Fernet(key.encode()).decrypt(token_file.read_bytes()).decode() if key else None
    except (OSError, InvalidToken, ValueError, UnicodeError):
        raise RuntimeError("No se pudo descifrar el token IBKR") from None
    query_id = os.environ.get("IBKR_FLEX_QUERY_ID")
    if not token or not query_id:
        raise RuntimeError("IBKR Flex no configurado: faltan credenciales o ID de consulta")
    try:
        if reference is None:
            response = requests.get(
                f"{BASE_URL}/SendRequest",
                params={"t": token, "q": query_id, "v": "3"},
                headers={"User-Agent": "FondoCapital/1.0"},
                timeout=(10, 30),
            )
        else:
            response = requests.get(
                f"{BASE_URL}/GetStatement",
                params={"t": token, "q": reference, "v": "3"},
                headers={"User-Agent": "FondoCapital/1.0"},
                timeout=(10, 30),
            )
        response.raise_for_status()
        if len(response.content) > 20 * 1024 * 1024:
            raise ValueError("Respuesta demasiado grande")
        root = ET.fromstring(response.content)
    except requests.RequestException:
        # No registrar la excepción: requests puede incluir el token en la URL.
        raise self.retry(kwargs={"reference": reference}, countdown=60) from None
    except (ET.ParseError, ValueError):
        raise RuntimeError("Formato de respuesta IBKR Flex inválido") from None

    if root.tag == "FlexStatementResponse":
        status = root.findtext("Status")
        if reference is None and status == "Success":
            code = root.findtext("ReferenceCode")
            if code and code.isdigit():
                raise self.retry(kwargs={"reference": code}, countdown=10)
        error_code = root.findtext("ErrorCode")
        if error_code in {"1001", "1004", "1005", "1006", "1007", "1008", "1009", "1018", "1019", "1021"}:
            raise self.retry(kwargs={"reference": reference}, countdown=60)
        raise RuntimeError(f"IBKR Flex rechazó la consulta (código {error_code or 'desconocido'})")

    if root.tag != "FlexQueryResponse" or not root.findall(".//FlexStatement"):
        raise RuntimeError("IBKR Flex devolvió un informe inesperado")

    try:
        snapshot = parse_snapshot(response.content)
    except (ValueError, KeyError, ArithmeticError, ET.ParseError):
        raise RuntimeError("El informe IBKR no contiene datos de valoración válidos") from None

    directory = Path(settings.BASE_DIR) / ".local" / "ibkr"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    history = directory / "history"
    history.mkdir(mode=0o700, exist_ok=True)
    os.chmod(history, 0o700)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".flex-", delete=False) as out:
            temp_path = Path(out.name)
            os.fchmod(out.fileno(), 0o600)
            out.write(response.content)
        os.replace(temp_path, history / f"{snapshot['date']}.xml")
        temp_path = None
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".flex-", delete=False) as out:
            temp_path = Path(out.name)
            os.fchmod(out.fileno(), 0o600)
            out.write(response.content)
        os.replace(temp_path, directory / "latest.xml")
    except OSError:
        if temp_path:
            temp_path.unlink(missing_ok=True)
        raise RuntimeError("No se pudo guardar el informe IBKR") from None
    logger.info("Informe IBKR descargado; no se han modificado posiciones ni valoraciones")
