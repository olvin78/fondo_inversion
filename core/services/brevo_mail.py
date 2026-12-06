"""Backend de correo transaccional para las notificaciones de Django."""
import logging
from email.utils import parseaddr

import requests
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

from .email_service import BREVO_API_URL

logger = logging.getLogger(__name__)


class MailDeliveryUnavailable(Exception):
    """El proveedor no aceptó el mensaje o no está disponible."""


def _address(value):
    name, address = parseaddr(value)
    return {"email": address, **({"name": name} if name else {})}


class BrevoEmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        sent = 0
        for message in email_messages or ():
            if not message.recipients():
                continue
            try:
                self._send(message)
            except MailDeliveryUnavailable:
                if not self.fail_silently:
                    raise
            else:
                sent += 1
        return sent

    def _send(self, message):
        if not settings.BREVO_API_KEY:
            raise MailDeliveryUnavailable("Brevo no está configurado")

        payload = {
            "sender": _address(message.from_email),
            "subject": message.subject,
        }
        for kind in ("to", "cc", "bcc"):
            recipients = getattr(message, kind)
            if recipients:
                payload[kind] = [_address(value) for value in recipients]
        if message.reply_to:
            payload["replyTo"] = _address(message.reply_to[0])

        payload["htmlContent" if message.content_subtype == "html" else "textContent"] = message.body
        for content, mime_type in getattr(message, "alternatives", ()):
            if mime_type == "text/html":
                payload["htmlContent"] = content
        if message.attachments:
            raise MailDeliveryUnavailable("Este backend no admite adjuntos de Django")

        try:
            response = requests.post(
                BREVO_API_URL,
                headers={"api-key": settings.BREVO_API_KEY, "accept": "application/json"},
                json=payload,
                timeout=(4, 10),
            )
        except requests.RequestException:
            logger.warning("No se pudo conectar con Brevo para correo de Django")
            raise MailDeliveryUnavailable("Brevo no respondió") from None
        if response.status_code not in (200, 201, 202):
            logger.warning("Brevo rechazó el correo de Django (HTTP %s)", response.status_code)
            raise MailDeliveryUnavailable("Brevo no aceptó el correo")
