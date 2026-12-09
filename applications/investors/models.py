from django.db import models
from django.conf import settings
from django.contrib.auth import get_user_model
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction as db_transaction
from core.utils.decimal import quantize_4, round4


User = get_user_model()


class Invitation(models.Model):
    PURPOSES = [
        ("PARTICIPATE", "Participar en el proyecto"),
        ("MEETING", "Reunión"),
        ("COLLABORATE", "Colaboración"),
        ("OTHER", "Otro"),
    ]

    first_name = models.CharField("Nombre", max_length=80)
    email = models.EmailField("Correo electrónico", blank=True)
    purpose = models.CharField("Motivo", max_length=20, choices=PURPOSES)
    fund = models.ForeignKey("funds.Fund", verbose_name="Fondo", null=True, blank=True, on_delete=models.PROTECT, related_name="invitations")
    notes = models.TextField("Notas internas", blank=True, max_length=1000)
    saved_at = models.DateTimeField("Fecha de guardado", null=True, blank=True)
    sent_at = models.DateTimeField("Fecha de envío", null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="created_invitations")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Borrador de invitación"
        verbose_name_plural = "Borradores de invitación"

    def __str__(self):
        return f"{self.first_name} · {self.get_purpose_display()}"

    @property
    def reference(self):
        return f"INVIT-{self.pk:06d}" if self.pk else ""

    @property
    def is_draft(self):
        return self.saved_at is None and self.sent_at is None


class InvitationSend(models.Model):
    """Cada envío de una invitación, para conservar a qué correos se envió."""

    invitation = models.ForeignKey(
        Invitation, on_delete=models.CASCADE, related_name="sends",
    )
    email = models.EmailField("Correo destinatario")
    sent_at = models.DateTimeField(auto_now_add=True)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="invitation_sends",
    )

    class Meta:
        ordering = ["-sent_at", "-id"]
        verbose_name = "Envío de invitación"
        verbose_name_plural = "Envíos de invitación"

    def __str__(self):
        return f"{self.email} · {self.invitation_id}"


# =========================
# PERFIL DEL INVERSOR
# =========================

class Investor(models.Model):
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="investor_profile"
    )

    # Datos personales / KYC básico
    document_id = models.CharField(
        max_length=20,
        unique=True,
        help_text="DNI / Pasaporte",
        null=True,
        blank=True
    )
    phone = models.CharField(
        max_length=20,
        blank=True,
        null=True,
    )
    birth_date = models.DateField(
        blank=True,
        null=True
    )
    address = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Dirección física"
    )
    city = models.CharField(
        max_length=100,
        blank=True,
        null=True
    )
    postal_code = models.CharField(
        max_length=20,
        blank=True,
        null=True
    )
    country = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        default="España"
    )

    # Identificador estratégico (para no mostrar IDs bajos a clientes)
    client_code = models.CharField(
        max_length=20,
        unique=True,
        blank=True,
        null=True,
        help_text="Código estratégico de cliente (ej: INV-501)"
    )

    # Perfil de riesgo del inversor
    RISK_LEVELS = [
        ("LOW", "Bajo"),
        ("MEDIUM", "Medio"),
        ("HIGH", "Alto"),
    ]
    risk_level = models.CharField(
        max_length=20,
        choices=RISK_LEVELS,
        default="MEDIUM",
        null=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        # Primero guardamos para tener un ID si es nuevo (necesario para el código)
        is_new = self.pk is None
        super().save(*args, **kwargs)

        if is_new and not self.client_code:
            # Generamos el código estratégico (BASE 500)
            self.client_code = f"INV-{500 + self.id:03d}"
            # Guardamos solo el campo client_code
            super().save(update_fields=["client_code"])

    def get_fund_positions(self):
        """
        Devuelve todas las posiciones del inversor en fondos.
        """
        return self.fund_positions.select_related("fund")

    def get_first_fund_position(self):
        """
        Devuelve la primera posición del inversor (si existe).
        """
        return self.fund_positions.first()

    class Meta:
        verbose_name = "Inversor"
        verbose_name_plural = "Inversores"

    def __str__(self):
        return f"Inversor: {self.user.username} ({self.client_code})"

# =========================================
# PARTICIPACIONES DEL INVERSOR EN UN FONDO
# =========================================
from decimal import Decimal


class InvestorFund(models.Model):
    investor = models.ForeignKey(
        Investor,
        on_delete=models.CASCADE,
        related_name="fund_positions"
    )

    fund = models.ForeignKey(
        "funds.Fund",
        on_delete=models.CASCADE,
        related_name="investors"
    )

    participations = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        default=Decimal("0.0000")
    )

    average_price = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        default=Decimal("0.0000")
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Participación de Inversor"
        verbose_name_plural = "Participaciones de Inversores"
        unique_together = ("investor", "fund")

    def __str__(self):
        return f"{self.investor.user.username} → {self.fund.name} ({self.participations} part.)"

    def current_value(self) -> Decimal:
        """
        Valor actual de la posición del inversor en el fondo
        """
        nav = self.fund.current_nav()
        return quantize_4(self.participations * nav)

    def apply_transaction(self, transaction):
        """
        Aplica una transacción BUY/BONUS (suman) o SELL (resta) al inversor
        y sincroniza las participaciones del fondo
        """

        # 🔒 Validación básica
        if transaction.participations <= 0:
            raise ValidationError(
                "Las participaciones deben ser mayores que cero."
            )

        if transaction.transaction_type in ("BUY", "BONUS"):

            # 🔒 Bloquear nuevas aportaciones si el fondo está cerrado
            # (BONUS no es una aportacion: se asigna aunque el fondo este cerrado)
            # (una anulacion tampoco: deshace un reembolso aunque el fondo este cerrado)
            if transaction.transaction_type == "BUY" and not self.fund.is_open and not transaction.reversal_of_id:
                raise ValidationError(
                    "El fondo está cerrado y no acepta nuevas aportaciones."
                )

            total_cost = (
                self.participations * self.average_price
                + transaction.participations * transaction.nav_price
            )
            total_parts = self.participations + transaction.participations

            self.average_price = quantize_4(
                total_cost / total_parts
            )
            self.participations = round4(total_parts)

            # 🔁 Actualizar participaciones del fondo
            self.fund.participations = round4(self.fund.participations + transaction.participations)

        elif transaction.transaction_type == "SELL":

            if transaction.participations > self.participations:
                raise ValidationError(
                    "No se pueden vender más participaciones de las disponibles."
                )

            self.participations = round4(self.participations - transaction.participations)
            self.fund.participations = round4(self.fund.participations - transaction.participations)

        # 🔒 Evitar negativos por seguridad
        self.fund.participations = max(
            self.fund.participations,
            Decimal("0.0000")
        )

        # Guardar cambios
        self.fund.save(update_fields=["participations"])
        self.save()

class InvestorFundTransaction(models.Model):

    BUY = "BUY"
    SELL = "SELL"
    
    BONUS = "BONUS"

    TRANSACTION_TYPES = [
        (BUY, "Compra"),
        (SELL, "Venta"),
        (BONUS, "Bonus"),
    ]

    investor = models.ForeignKey(
        "investors.Investor",
        on_delete=models.CASCADE,
        related_name="fund_transactions"
    )

    fund = models.ForeignKey(
        "funds.Fund",
        on_delete=models.CASCADE,
        related_name="transactions"
    )

    transaction_type = models.CharField(
        max_length=8,
        choices=TRANSACTION_TYPES
    )

    participations = models.DecimalField(
        max_digits=18,
        decimal_places=6
    )

    nav_price = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        editable=False   # 🔒 no editable
    )

    amount = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        editable=False   # 🔒 calculado
    )

    created_at = models.DateTimeField(auto_now_add=True)

    reference = models.CharField(
        max_length=255,
        blank=True
    )

    # Correccion de errores sin borrar: un movimiento contrario enlazado al original.
    reversal_of = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reversal",
        help_text="Movimiento que este anula",
    )
    note = models.CharField(max_length=255, blank=True, help_text="Motivo (anulaciones)")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        verbose_name = "Transacción de Inversor"
        verbose_name_plural = "Transacciones de Inversores"
        ordering = ("-created_at",)

    def __str__(self):
        return f"[{self.transaction_type}] {self.investor.user.username} - {self.fund.name}"



    def save(self, *args, **kwargs):
        is_new = self.pk is None

        if not self.nav_price:
            self.nav_price = round4(self.fund.current_nav())

        self.amount = round4(self.participations * self.nav_price)

        with db_transaction.atomic():
            super().save(*args, **kwargs)

            if is_new:
                position, _ = InvestorFund.objects.get_or_create(
                    investor=self.investor,
                    fund=self.fund,
                    defaults={
                        "participations": Decimal("0.0000"),
                        "average_price": Decimal("0.0000"),
                    }
                )

                position.apply_transaction(self)


class ClientRequest(models.Model):
    """
    Solicitud de aportacion o reembolso que el inversor envia desde su area.

    Flujo: PENDING -> APPROVED -> EXECUTED. Tambien puede terminar en REJECTED
    (la rechaza el gestor) o CANCELLED (la retira el propio inversor antes de
    ejecutarse). Al ejecutarse se enlaza la transaccion real que genera.
    """

    class Kind(models.TextChoices):
        CONTRIBUTION = "CONTRIBUTION", "Aportación"
        WITHDRAWAL = "WITHDRAWAL", "Reembolso"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pendiente"
        APPROVED = "APPROVED", "Aprobada"
        EXECUTED = "EXECUTED", "Ejecutada"
        REJECTED = "REJECTED", "Rechazada"
        CANCELLED = "CANCELLED", "Cancelada"

    investor = models.ForeignKey(
        "investors.Investor",
        on_delete=models.CASCADE,
        related_name="client_requests",
    )
    fund = models.ForeignKey(
        "funds.Fund",
        on_delete=models.CASCADE,
        related_name="client_requests",
    )
    kind = models.CharField(max_length=12, choices=Kind.choices)
    amount = models.DecimalField(
        max_digits=18, decimal_places=4, null=True, blank=True,
        help_text="Importe bruto solicitado (aportaciones)",
    )
    participations = models.DecimalField(
        max_digits=18, decimal_places=6, null=True, blank=True,
        help_text="Participaciones solicitadas (reembolsos)",
    )
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING,
    )
    note = models.TextField("Mensaje del inversor", blank=True, max_length=1000)
    staff_note = models.TextField("Nota del gestor", blank=True, max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="reviewed_client_requests",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    executed_at = models.DateTimeField(null=True, blank=True)
    transaction = models.OneToOneField(
        "investors.InvestorFundTransaction",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="client_request",
    )

    class Meta:
        verbose_name = "Solicitud de inversor"
        verbose_name_plural = "Solicitudes de inversores"
        ordering = ("-created_at", "-id")
        indexes = [
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["investor", "status"]),
        ]

    def __str__(self):
        return f"{self.reference} · {self.investor.user.username} · {self.get_kind_display()}"

    @property
    def reference(self):
        return f"SOL-{self.pk:05d}" if self.pk else ""

    # --- Estados ---
    @property
    def is_pending(self):
        return self.status == self.Status.PENDING

    @property
    def is_approved(self):
        return self.status == self.Status.APPROVED

    @property
    def is_executed(self):
        return self.status == self.Status.EXECUTED

    @property
    def is_rejected(self):
        return self.status == self.Status.REJECTED

    @property
    def is_cancelled(self):
        return self.status == self.Status.CANCELLED

    @property
    def is_open(self):
        return self.status in {self.Status.PENDING, self.Status.APPROVED}

    @property
    def step(self):
        """Paso del proceso (1 solicitud, 2 aprobada, 3 ejecutada)."""
        return {
            self.Status.PENDING: 1,
            self.Status.APPROVED: 2,
            self.Status.EXECUTED: 3,
        }.get(self.status, 0)

    # --- Textos ---
    @property
    def is_contribution(self):
        return self.kind == self.Kind.CONTRIBUTION

    @property
    def target_display(self):
        if self.is_contribution:
            return f"{self.amount:.2f} €" if self.amount is not None else "—"
        return f"{self.participations:.4f} participaciones" if self.participations is not None else "—"


class Notification(models.Model):

    TEMPLATE_CHOICES = [
        ("GENERAL", "Aviso general"),
        ("ASSETS", "Informe de activos"),
        ("WELCOME", "Documento de bienvenida"),
        ("MONTHLY", "Informe mensual"),
        ("BUY_REPORT", "Reporte de compra"),
        ("SELL_REPORT", "Reporte de venta"),
        ("CUSTOM", "Informe personalizado"),
    ]

    investor = models.ForeignKey(
        Investor,
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
        help_text="Inversor al que pertenece el aviso"
    )

    title = models.CharField(max_length=200)

    template = models.CharField(
        max_length=20,
        choices=TEMPLATE_CHOICES
    )

    content = models.TextField()

    created_at = models.DateTimeField(auto_now_add=True)

    STATUS_CHOICES = [
        ("DRAFT", "Borrador"),
        ("PUBLISHED", "Publicado en el panel"),
        ("SENT", "Enviado"),
        ("ERROR", "Error"),
    ]

    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default="DRAFT"
    )

    class Meta:
        verbose_name = "Notificación"
        verbose_name_plural = "Notificaciones"

    def __str__(self):
        return f"[{self.status}] {self.title} -> {self.investor}"


class Communication(models.Model):
    """
    Modelo para comunicaciones formales entre gestores e inversores.
    """
    CATEGORY_CHOICES = [
        ("GENERAL", "Comunicado General"),
        ("INFO", "Informativo"),
        ("URGENT", "Aviso Urgente"),
        ("ACTION", "Acción requerida"),
        ("OPPORTUNITY", "Oportunidad de Inversión"),
        ("REPORT", "Reporte de Rendimiento"),
        ("MEETING", "Solicitud de Reunión"),
        ("TAX", "Fiscal / Legal"),
        ("OTHER", "Otros"),
    ]

    investor = models.ForeignKey(
        Investor,
        on_delete=models.CASCADE,
        related_name="communications"
    )
    sender = models.ForeignKey(
        "auth.User",
        on_delete=models.CASCADE,
        related_name="sent_communications"
    )
    identifier = models.CharField(
        max_length=20,
        unique=True,
        null=True,
        blank=True,
        editable=False,
        verbose_name="Identificador"
    )
    subject = models.CharField(max_length=255, verbose_name="Asunto")
    category = models.CharField(
        max_length=20,
        choices=CATEGORY_CHOICES,
        default="INFO"
    )
    message = models.TextField(verbose_name="Cuerpo del comunicado")
    attachment = models.FileField(
        upload_to="communications/attachments/",
        null=True,
        blank=True,
        verbose_name="Documento adjunto"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)
    
    # Para permitir hilos de respuesta formales
    parent = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="replies"
    )

    class Meta:
        verbose_name = "Comunicación"
        verbose_name_plural = "Comunicaciones"
        ordering = ["-created_at"]

    def _build_identifier(self):
        if not self.pk:
            return None
        return f"COM-{self.pk + 499}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)

        if not self.identifier:
            self.identifier = self._build_identifier()
            super().save(update_fields=["identifier"])

    def __str__(self):
        return f"{self.identifier or 'SIN-CODIGO'} - {self.subject} - {self.investor.user.username}"
