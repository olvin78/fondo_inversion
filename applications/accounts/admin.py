from django.contrib import admin
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError

from core.services.brevo_mail import MailDeliveryUnavailable

from .models import AuditEvent, SignupRequest
from .signup_requests import review_request, send_activation


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "event", "username", "ip")
    list_filter = ("event",)
    search_fields = ("username", "ip", "detail")
    readonly_fields = (
        "created_at", "user", "username", "event", "ip", "user_agent", "detail",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SignupRequest)
class SignupRequestAdmin(admin.ModelAdmin):
    list_display = ("email", "status", "created_at", "reviewed_by", "reviewed_at", "activated_at")
    list_filter = ("status",)
    search_fields = ("email",)
    readonly_fields = ("email", "status", "created_at", "reviewed_by", "reviewed_at", "activated_at")
    actions = ("approve", "reject", "resend_activation")

    def has_view_permission(self, request, obj=None):
        user = request.user
        return user.is_active and user.is_staff and user.is_superuser and (
            user.get_username() == settings.ACCOUNT_SIGNUP_APPROVER
        )

    def has_module_permission(self, request):
        return self.has_view_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_view_permission(request, obj)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def _email_link(self, request, signup):
        try:
            send_activation(request, signup)
        except ValidationError as exc:
            self.message_user(request, f"{signup.email}: {exc.messages[0]}", messages.WARNING)
        except MailDeliveryUnavailable:
            self.message_user(request, f"{signup.email}: no se pudo enviar el enlace. Puedes reenviarlo.", messages.ERROR)
        else:
            self.message_user(request, f"Enlace de activación enviado a {signup.email}.", messages.SUCCESS)

    @admin.action(permissions=["change"], description="Aprobar y enviar enlace de activación")
    def approve(self, request, queryset):
        for signup in queryset:
            try:
                signup = review_request(signup.pk, request.user, approve=True)
            except ValidationError as exc:
                self.message_user(request, f"{signup.email}: {exc.messages[0]}", messages.WARNING)
            else:
                self._email_link(request, signup)

    @admin.action(permissions=["change"], description="Rechazar solicitudes")
    def reject(self, request, queryset):
        for signup in queryset:
            try:
                review_request(signup.pk, request.user, approve=False)
            except ValidationError as exc:
                self.message_user(request, f"{signup.email}: {exc.messages[0]}", messages.WARNING)
            else:
                self.message_user(request, f"Solicitud de {signup.email} rechazada.", messages.SUCCESS)

    @admin.action(permissions=["change"], description="Reenviar enlace de activación")
    def resend_activation(self, request, queryset):
        for signup in queryset:
            self._email_link(request, signup)
