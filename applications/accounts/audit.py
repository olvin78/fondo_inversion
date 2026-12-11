"""Registro de auditoria y avisos de seguridad."""

import logging

from axes.signals import user_locked_out
from django.conf import settings
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.core.mail import send_mail
from django.dispatch import receiver
from django.utils import timezone
from hijack.signals import hijack_ended, hijack_started

from allauth.account.signals import password_changed
from allauth.mfa.signals import (
    authenticator_added,
    authenticator_removed,
    authenticator_reset,
)

from .models import AuditEvent


logger = logging.getLogger(__name__)


def _client_ip(request):
    if request is None:
        return None
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def _user_agent(request):
    if request is None:
        return ""
    return (request.META.get("HTTP_USER_AGENT") or "")[:255]


def record(request, event, user=None, username="", detail=""):
    """Guarda un evento sin romper nunca el flujo principal."""
    try:
        AuditEvent.objects.create(
            user=user if getattr(user, "pk", None) else None,
            username=(getattr(user, "username", "") or username or "")[:150],
            event=event,
            ip=_client_ip(request),
            user_agent=_user_agent(request),
            detail=detail[:2000],
        )
    except Exception:  # pragma: no cover - auditoria nunca debe tumbar la app
        logger.exception("No se pudo registrar el evento de auditoria %s", event)


def _alert_admin(subject, body):
    recipients = getattr(settings, "CONTACT_RECIPIENTS", [])
    if not recipients:
        return
    try:
        send_mail(
            subject,
            body,
            settings.DEFAULT_FROM_EMAIL,
            recipients,
            fail_silently=True,
        )
    except Exception:  # pragma: no cover
        logger.exception("No se pudo enviar el aviso de seguridad")


@receiver(user_logged_in, dispatch_uid="accounts.audit_login")
def on_login(sender, request, user, **kwargs):
    record(request, "login", user=user)
    # Sesion mas corta para gestores.
    if request is not None and (user.is_staff or user.is_superuser):
        request.session.set_expiry(getattr(settings, "STAFF_SESSION_SECONDS", 8 * 3600))
        _alert_admin(
            "FondoCapital · Inicio de sesión de administrador",
            (
                f"El usuario administrador '{user}' ha iniciado sesion.\n"
                f"IP: {_client_ip(request)}\n"
                f"Navegador: {_user_agent(request)}\n"
                f"Fecha: {timezone.now():%Y-%m-%d %H:%M:%S}"
            ),
        )


@receiver(user_login_failed, dispatch_uid="accounts.audit_login_failed")
def on_login_failed(sender, credentials, request=None, **kwargs):
    username = credentials.get("login") or credentials.get("username") or ""
    record(request, "login_failed", username=username)


@receiver(user_locked_out, dispatch_uid="accounts.audit_locked_out")
def on_locked_out(sender, request, username, ip_address, **kwargs):
    record(
        request,
        "locked_out",
        username=username,
        detail=f"IP: {ip_address}",
    )
    _alert_admin(
        "FondoCapital · Cuenta bloqueada por intentos fallidos",
        f"Se bloqueo el acceso para el usuario '{username}' desde la IP {ip_address}.",
    )


@receiver(password_changed, dispatch_uid="accounts.audit_password_changed")
def on_password_changed(sender, request, user, **kwargs):
    record(request, "password_changed", user=user)


@receiver(authenticator_added, dispatch_uid="accounts.audit_mfa_added")
def on_mfa_added(sender, request, user, authenticator, **kwargs):
    record(request, "mfa_added", user=user, detail=authenticator.type)


@receiver(authenticator_removed, dispatch_uid="accounts.audit_mfa_removed")
def on_mfa_removed(sender, request, user, authenticator, **kwargs):
    record(request, "mfa_removed", user=user, detail=authenticator.type)
    _alert_admin(
        "FondoCapital · Verificación en dos pasos desactivada",
        f"El usuario '{user}' ha desactivado su autenticador ({authenticator.type}).",
    )


@receiver(authenticator_reset, dispatch_uid="accounts.audit_mfa_reset")
def on_mfa_reset(sender, request, user, authenticator, **kwargs):
    record(request, "mfa_reset", user=user, detail=authenticator.type)


@receiver(hijack_started, dispatch_uid="accounts.audit_hijack_started")
def on_hijack_started(sender, request, hijacker, hijacked, **kwargs):
    record(
        request,
        "hijack_started",
        user=hijacker,
        detail=f"Suplantando a {hijacked}",
    )


@receiver(hijack_ended, dispatch_uid="accounts.audit_hijack_ended")
def on_hijack_ended(sender, request, hijacker, hijacked, **kwargs):
    record(
        request,
        "hijack_ended",
        user=hijacker,
        detail=f"Fin de suplantacion de {hijacked}",
    )
