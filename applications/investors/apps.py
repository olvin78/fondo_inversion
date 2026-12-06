from django.apps import AppConfig

class InvestorsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "applications.investors"

    def ready(self):
        from . import signals  # noqa: F401
