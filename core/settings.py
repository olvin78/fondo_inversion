from pathlib import Path
import os
from datetime import timedelta
from dotenv import load_dotenv
from decimal import getcontext

# --------------------------------------------------
# CARGA DE VARIABLES .ENV
# --------------------------------------------------
load_dotenv()

# --------------------------------------------------
# BASE DIR
# --------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent

# --------------------------------------------------
# VARIABLES DE ENTORNO
# --------------------------------------------------
# Por defecto, modo seguro: el modo depuracion solo se activa si DEBUG=True.
DEBUG = os.getenv("DEBUG", "False") == "True"

SECRET_KEY = os.getenv("SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        from django.core.exceptions import ImproperlyConfigured
        raise ImproperlyConfigured("Falta SECRET_KEY en el entorno de produccion.")
    SECRET_KEY = "clave-insegura-solo-para-desarrollo"

ALLOWED_HOSTS = os.getenv("ALLOWED_HOSTS", "").split(",")

# Direccion publica de la plataforma para los documentos (p. ej. https://fondocapital.example.com).
# Si esta vacia se usa la direccion desde la que se genera el documento.
SITE_URL = os.getenv("SITE_URL", "").rstrip("/")

CSRF_TRUSTED_ORIGINS = os.getenv(
    "CSRF_TRUSTED_ORIGINS", ""
).split(",")

# --------------------------------------------------
# INSTALLED APPS
# --------------------------------------------------
INSTALLED_APPS = [
    # Django
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "hijack",
    "axes",
    "django.contrib.sites",
    "django.contrib.gis",

    # allauth UI
    "allauth_ui",

    # allauth
    "allauth",
    "allauth.account",
    "allauth.mfa",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",

    # dependencias allauth-ui
    "widget_tweaks",
    "slippers",

    # Apps propias
    "applications.accounts",
    "applications.home",
    "applications.investors",
    "applications.products",
    #"applications.transactions",
    "applications.funds",

    #Leaflet
    "leaflet",
]

LEAFLET_CONFIG = {
    "DEFAULT_CENTER": (20, 0),
    "DEFAULT_ZOOM": 2,
}

SITE_ID = 1

# --------------------------------------------------
# MIDDLEWARE
# --------------------------------------------------
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "core.mfa_middleware.MFARequiredMiddleware",
    "core.admin_guard.AdminMFARequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "hijack.middleware.HijackUserMiddleware",
    "core.account_mail_middleware.AccountMailUnavailableMiddleware",
    "axes.middleware.AxesMiddleware",
]

# --------------------------------------------------
# URL / WSGI
# --------------------------------------------------
ROOT_URLCONF = "core.urls"
WSGI_APPLICATION = "core.wsgi.application"

# --------------------------------------------------
# TEMPLATES
# --------------------------------------------------
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "applications.investors.context_processors.communication_notifications",
            ],
        },
    },
]

# --------------------------------------------------
# DATABASE
# --------------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        "NAME": os.getenv("DB_NAME"),
        "USER": os.getenv("DB_USER"),
        "PASSWORD": os.getenv("DB_PASSWORD"),
        "HOST": os.getenv("DB_HOST", "127.0.0.1"),
        "PORT": os.getenv("DB_PORT", "5432"),
    }
}
# --------------------------------------------------
# PASSWORD VALIDATORS
# --------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --------------------------------------------------
# IDIOMA / TIMEZONE
# --------------------------------------------------
LANGUAGE_CODE = "es-es"
TIME_ZONE = "Europe/Madrid"

# Redis se utiliza únicamente como broker para tareas asíncronas.
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://redis:6379/0")
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_IGNORE_RESULT = True
IBKR_MAP_FUND_SLUG = os.getenv("IBKR_MAP_FUND_SLUG", "fondo-capital")
from celery.schedules import crontab

CELERY_BEAT_SCHEDULE = {
    "fondo-capital-2026-fee-notice": {
        "task": "applications.investors.tasks.publish_annual_closing_notice",
        "schedule": crontab(hour=9, minute=0, day_of_month=15, month_of_year=1),
    },
}
if os.getenv("IBKR_FLEX_KEY") and os.getenv("IBKR_FLEX_QUERY_ID"):
    CELERY_BEAT_SCHEDULE["ibkr-flex-daily"] = {
        "task": "applications.investors.tasks.sync_ibkr_flex",
        "schedule": crontab(hour=7, minute=0),
    }
USE_I18N = True
USE_TZ = True

# --------------------------------------------------
# STATIC / MEDIA
# --------------------------------------------------
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# --------------------------------------------------
# AUTH / ALLAUTH
# --------------------------------------------------
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]

LOGIN_REDIRECT_URL = "/investors/dashboard/"
LOGOUT_REDIRECT_URL = "/"

ACCOUNT_EMAIL_VERIFICATION = "mandatory"
ACCOUNT_ADAPTER = "applications.accounts.adapters.ApprovalAccountAdapter"
SOCIALACCOUNT_ADAPTER = "applications.accounts.adapters.ApprovalSocialAccountAdapter"
ACCOUNT_SIGNUP_APPROVER = os.getenv("ACCOUNT_SIGNUP_APPROVER", "olvin")
ACCOUNT_LOGIN_ON_EMAIL_CONFIRMATION = True
ACCOUNT_SIGNUP_REDIRECT_URL = "accounts:signup_complete"
ACCOUNT_LOGIN_METHODS = ["email", "username"]
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
ACCOUNT_FORMS = {"change_password": "applications.accounts.forms.ClientChangePasswordForm"}
ACCOUNT_DEFAULT_HTTP_PROTOCOL = os.getenv("ACCOUNT_DEFAULT_HTTP_PROTOCOL")
ACCOUNT_EMAIL_SUBJECT_PREFIX = "FondoCapital · "

# --------------------------------------------------
# DOBLE FACTOR (TOTP / Google Authenticator)
# --------------------------------------------------
MFA_SUPPORTED_TYPES = ["totp", "recovery_codes"]
MFA_TOTP_ISSUER = "FondoCapital"
MFA_PASSKEY_LOGIN_ENABLED = False
# Pedir la contrasena de nuevo para acciones sensibles (cambiar contrasena,
# email o desactivar el 2FA).
MFA_REAUTHENTICATION_REQUIRED = True
ACCOUNT_REAUTHENTICATION_REQUIRED = True
ACCOUNT_REAUTHENTICATION_TIMEOUT = 300
# El doble factor es una recomendacion, no un requisito.
# Pon MFA_REQUIRED=True en el .env si algun dia quieres exigirlo.
MFA_REQUIRED = os.getenv("MFA_REQUIRED", "False") == "True"
# Rutas donde el middleware no obliga a tener el 2FA activo.
MFA_EXEMPT_PREFIXES = [
    "/accounts/2fa/",
    "/accounts/logout/",
    "/accounts/login/",
    "/accounts/password/",
    "/accounts/reset/",
    "/accounts/confirm-email/",
    "/accounts/verify-email/",
    "/accounts/email/",
    "/accounts/reauthenticate/",
    "/accounts/signup/",
    "/admin/",
    "/static/",
    "/media/",
    "/hijack/",
]

# --------------------------------------------------
# BLOQUEO POR FUERZA BRUTA (django-axes)
# --------------------------------------------------
AXES_FAILURE_LIMIT = int(os.getenv("AXES_FAILURE_LIMIT", "5"))
AXES_COOLOFF_TIME = timedelta(minutes=int(os.getenv("AXES_COOLOFF_MINUTES", "15")))
# Bloquea la combinacion usuario + IP tras los intentos fallidos.
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_USERNAME_FORM_FIELD = "login"
AXES_RESET_ON_SUCCESS = True
AXES_LOCKOUT_MESSAGE = "Demasiados intentos fallidos. Inténtalo de nuevo más tarde."

# --------------------------------------------------
# ADMIN DE DJANGO
# --------------------------------------------------
# Oculto por defecto en produccion; se puede activar con ADMIN_ENABLED=True.
ADMIN_ENABLED = os.getenv("ADMIN_ENABLED", "True" if DEBUG else "False") == "True"
# Solo este usuario (autenticado en la web) puede ver el admin.
ADMIN_USERNAMES = [
    name.strip() for name in os.getenv("ADMIN_USERNAMES", "olvin").split(",") if name.strip()
]
# Exigir codigo TOTP para entrar en /admin/ y cuanto dura la verificacion.
ADMIN_MFA_TIMEOUT_SECONDS = int(os.getenv("ADMIN_MFA_TIMEOUT_SECONDS", "1800"))
# Lista opcional de IPs permitidas para /admin/ (separadas por comas).
ADMIN_ALLOWED_IPS = [
    ip.strip() for ip in os.getenv("ADMIN_ALLOWED_IPS", "").split(",") if ip.strip()
] or None
# Duracion de la sesion de los gestores (por defecto 8 horas).
STAFF_SESSION_SECONDS = int(os.getenv("STAFF_SESSION_SECONDS", str(8 * 3600)))
BREVO_API_KEY = os.getenv("BREVO_API_KEY")

# En desarrollo, allauth guarda los correos en un buzón local en vez de
# intentar conectarse a un SMTP inexistente. Producción reutiliza Brevo.
EMAIL_BACKEND = os.getenv("DJANGO_EMAIL_BACKEND") or (
    "django.core.mail.backends.filebased.EmailBackend"
    if DEBUG else "core.services.brevo_mail.BrevoEmailBackend"
)
if DEBUG and EMAIL_BACKEND == "django.core.mail.backends.filebased.EmailBackend":
    EMAIL_FILE_PATH = BASE_DIR / ".local" / "account-mail"
    EMAIL_FILE_PATH.mkdir(mode=0o700, parents=True, exist_ok=True)

DEFAULT_FROM_EMAIL = os.getenv(
    "DEFAULT_FROM_EMAIL",
    "Fondo Capital <info@fondocapital.olvinduarte.com>",
)
CONTACT_RECIPIENTS = [
    email.strip()
    for email in os.getenv("CONTACT_RECIPIENTS", "duarteolvin30@gmail.com").split(",")
    if email.strip()
]

# --------------------------------------------------
# GOOGLE LOGIN
# --------------------------------------------------
SOCIALACCOUNT_PROVIDERS = {"google": {"SCOPE": ["profile", "email"]}}
google_client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
google_secret_key = os.getenv("GOOGLE_SECRET_KEY", "").strip()
if google_client_id and google_secret_key:
    SOCIALACCOUNT_PROVIDERS["google"].update({
        "APP": {
            "client_id": google_client_id,
            "secret": google_secret_key,
            "key": "",
        },
    })

ALLAUTH_UI_THEME = "corporate"

# --------------------------------------------------
# RECAPTCHA V3
# --------------------------------------------------
RECAPTCHA_SITE_KEY = os.getenv("RECAPTCHA_SITE_KEY", "")
RECAPTCHA_SECRET_KEY = os.getenv("RECAPTCHA_SECRET_KEY", "")
RECAPTCHA_THRESHOLD = float(os.getenv("RECAPTCHA_THRESHOLD", "0.5"))

# --------------------------------------------------
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
# --------------------------------------------------
# COMISIONES DEL GESTOR
# --------------------------------------------------
# Usuario que recibe las comisiones de gestion (en participaciones).
FUND_FEE_RECIPIENT = os.getenv("FUND_FEE_RECIPIENT", "olvin")
FUND_ENTRY_FEE_RATE = os.getenv("FUND_ENTRY_FEE_RATE", "0.01")

# --------------------------------------------------
# TIPOS DE CAMBIO (para la ficha del fondo)
# --------------------------------------------------
# Unidades de cada divisa por 1 EUR. Referencia BCE; actualizables por entorno.
FX_EURUSD = float(os.getenv("FX_EURUSD", "1.0801"))
FX_EURGBP = float(os.getenv("FX_EURGBP", "0.83413"))

# Hijack Config
HIJACK_PERMISSION_CHECK = "core.hijack_permissions.can_hijack"
# Sin el recuadro flotante de la libreria: las plantillas muestran su propia franja "Estás viendo… como".
HIJACK_INSERT_BEFORE = None
HIJACK_LOGOUT_REDIRECT_URL = "/investors/list/"  # O donde prefieras volver al salir
getcontext().prec = 28  # precisión interna alta


# --------------------------------------------------
# SEGURIDAD EN PRODUCCION (la web se sirve por HTTPS)
# --------------------------------------------------
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SESSION_COOKIE_HTTPONLY = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "same-origin"
    X_FRAME_OPTIONS = "DENY"
