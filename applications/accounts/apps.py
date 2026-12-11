from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "applications.accounts"

    def ready(self):
        from django.contrib.auth.signals import user_logged_in

        from core.mfa_middleware import MFARequiredMiddleware

        def clear_mfa_recommendation(sender, request, user, **kwargs):
            if request is not None:
                request.session.pop(MFARequiredMiddleware.RECOMMEND_SESSION_KEY, None)

        user_logged_in.connect(
            clear_mfa_recommendation,
            dispatch_uid="accounts.clear_mfa_recommendation",
        )

        # Conecta los receptores de auditoria de seguridad.
        from . import audit  # noqa: F401
