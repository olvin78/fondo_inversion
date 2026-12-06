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
