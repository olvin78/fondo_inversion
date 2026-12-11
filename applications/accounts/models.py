from django.conf import settings
from django.db import models


class SignupRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pendiente"
        APPROVED = "approved", "Aprobada"
        REJECTED = "rejected", "Rechazada"
        ACTIVATED = "activated", "Activada"

    email = models.EmailField("Correo electrónico", unique=True)
    status = models.CharField("Estado", max_length=12, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField("Fecha de solicitud", auto_now_add=True)
    reviewed_at = models.DateTimeField("Fecha de revisión", blank=True, null=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="reviewed_signup_requests", verbose_name="Revisada por",
    )
    activated_at = models.DateTimeField("Fecha de activación", blank=True, null=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Solicitud de cuenta"
        verbose_name_plural = "Solicitudes de cuenta"

    def __str__(self):
        return self.email


class AuditEvent(models.Model):
    """Registro de eventos de seguridad de la cuenta."""

    created_at = models.DateTimeField("Fecha", auto_now_add=True, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_events",
        verbose_name="Usuario",
    )
    username = models.CharField("Nombre de usuario", max_length=150, blank=True)
    event = models.CharField("Evento", max_length=40, db_index=True)
    ip = models.GenericIPAddressField("IP", null=True, blank=True)
    user_agent = models.CharField("Navegador", max_length=255, blank=True)
    detail = models.TextField("Detalle", blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Evento de seguridad"
        verbose_name_plural = "Eventos de seguridad"

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} · {self.event} · {self.username or self.user}"
