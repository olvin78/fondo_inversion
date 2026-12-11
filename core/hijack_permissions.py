
"""Politica de seguridad para la suplantacion de usuarios."""

from django.conf import settings


def can_hijack(hijacker, hijacked):
    """
    1. Solo los usuarios autorizados para el admin pueden suplantar.
    2. El hijacked NO puede ser superusuario.
    3. Un staff no puede impersonar a otro staff.
    """
    allowed = set(getattr(settings, "ADMIN_USERNAMES", ["olvin"]) or ["olvin"])
    if hijacker.get_username() not in allowed:
        return False

    if not hijacker.is_staff and not hijacker.is_superuser:
        return False

    if hijacked.is_superuser:
        return False

    if hijacker.is_staff and not hijacker.is_superuser and hijacked.is_staff:
        return False

    return True
