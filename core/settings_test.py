"""Configuración para la suite de tests.

Se apoya en core.settings y solo cambia lo necesario para que los tests sean
deterministas en cualquier entorno (local o servidor):

- Activa el admin de Django, que algunos tests usan para aprobar solicitudes.
- Retira los middleware de 2FA: los usuarios de prueba no tienen TOTP.
- Usa el backend de email en memoria para no enviar correos reales.

Uso: python manage.py test --settings=core.settings_test
"""

from .settings import *  # noqa: F401,F403

ADMIN_ENABLED = True

MIDDLEWARE = [  # noqa: F405
    middleware
    for middleware in MIDDLEWARE  # noqa: F405
    if middleware
    not in (
        "core.mfa_middleware.MFARequiredMiddleware",
        "core.admin_guard.AdminMFARequiredMiddleware",
    )
]

EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
