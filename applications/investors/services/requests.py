"""
Flujo de solicitudes de aportacion y reembolso del inversor.

El inversor crea una solicitud (PENDING). El gestor la aprueba (APPROVED) o la
rechaza (REJECTED). Al ejecutarla (EXECUTED) se registra la operacion real con
los mismos servicios que usa el panel del gestor, al valor de participacion
publicado mas reciente del fondo.

Todas las transiciones se hacen con la fila bloqueada para que dos clics (o dos
gestores) no puedan ejecutar dos veces la misma solicitud.
"""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from applications.funds.models import ValorDiarioFondo
from applications.investors.models import ClientRequest, Communication, InvestorFund
from applications.investors.services.participations import buy_participations, sell_participations


def current_nav(fund):
    """Ultima valoracion publicada del fondo, o None si todavia no hay."""
    return fund.valores_diarios.order_by("-fecha", "-id").first()


def _lock(request_obj):
    return ClientRequest.objects.select_for_update().select_related("investor__user", "fund").get(pk=request_obj.pk)


def _notify(request_obj, user, subject, message):
    """Aviso en la bandeja del inversor (misma infraestructura que Comunicaciones)."""
    if user is None:
        return None
    if request_obj.is_executed:
        category = "REPORT"
    elif request_obj.is_approved:
        category = "INFO"
    else:
        category = "ACTION"
    return Communication.objects.create(
        investor=request_obj.investor,
        sender=user,
        subject=subject,
        category=category,
        message=message,
    )


def approve_request(request_obj, user, staff_note=""):
    """Pasa una solicitud pendiente a aprobada. No mueve dinero."""
    with transaction.atomic():
        req = _lock(request_obj)
        if req.status == ClientRequest.Status.APPROVED:
            return req
        if req.status != ClientRequest.Status.PENDING:
            raise ValidationError("Solo se pueden aprobar solicitudes pendientes.")

        req.status = ClientRequest.Status.APPROVED
        req.reviewed_by = user
        req.reviewed_at = timezone.now()
        if staff_note:
            req.staff_note = staff_note
        req.save(update_fields=["status", "reviewed_by", "reviewed_at", "staff_note", "updated_at"])

    _notify(
        req, user,
        f"Solicitud {req.reference} aprobada",
        f"Tu solicitud de {req.get_kind_display().lower()} por {req.target_display} "
        f"en {req.fund.name} ha sido aprobada. Se ejecutará al valor de participación "
        f"vigente en ese momento.",
    )
    return req


def reject_request(request_obj, user, staff_note=""):
    """Rechaza una solicitud pendiente o aprobada, con motivo opcional."""
    with transaction.atomic():
        req = _lock(request_obj)
        if req.status in {ClientRequest.Status.REJECTED, ClientRequest.Status.CANCELLED}:
            return req
        if req.status == ClientRequest.Status.EXECUTED:
            raise ValidationError("Una solicitud ejecutada no se puede rechazar.")

        req.status = ClientRequest.Status.REJECTED
        req.reviewed_by = user
        req.reviewed_at = timezone.now()
        if staff_note:
            req.staff_note = staff_note
        req.save(update_fields=["status", "reviewed_by", "reviewed_at", "staff_note", "updated_at"])

    reason = f"\n\nMotivo: {staff_note}" if staff_note else ""
    _notify(
        req, user,
        f"Solicitud {req.reference} rechazada",
        f"Tu solicitud de {req.get_kind_display().lower()} por {req.target_display} "
        f"en {req.fund.name} no se ha podido tramitar.{reason}",
    )
    return req


def execute_request(request_obj, user):
    """
    Ejecuta la solicitud al ultimo valor de participacion publicado.

    Devuelve (solicitud, transaccion). Si algo falla no queda ni la operacion
    ni el cambio de estado.
    """
    with transaction.atomic():
        req = _lock(request_obj)
        if req.status == ClientRequest.Status.EXECUTED:
            raise ValidationError("Esta solicitud ya se ha ejecutado.")
        if req.status not in {ClientRequest.Status.PENDING, ClientRequest.Status.APPROVED}:
            raise ValidationError("Solo se pueden ejecutar solicitudes pendientes o aprobadas.")

        valuation = current_nav(req.fund)
        if valuation is None or valuation.nav <= 0:
            raise ValidationError(
                f"El fondo {req.fund.name} todavía no tiene un valor de participación publicado."
            )

        if req.kind == ClientRequest.Kind.CONTRIBUTION:
            if not req.amount or req.amount <= 0:
                raise ValidationError("La solicitud no tiene un importe válido.")
            tx = buy_participations(
                investor=req.investor, fund=req.fund, amount=req.amount,
                nav_price=valuation.nav, executed_by=user.username, created_by=user,
            )
        else:
            position = InvestorFund.objects.filter(investor=req.investor, fund=req.fund).first()
            if position is None or position.participations < req.participations:
                available = position.participations if position else Decimal("0")
                raise ValidationError(
                    f"El inversor ya no tiene suficientes participaciones "
                    f"(disponibles: {available:.4f})."
                )
            tx = sell_participations(
                investor=req.investor, fund=req.fund, participations=req.participations,
                nav_price=valuation.nav, executed_by=user.username, created_by=user,
            )

        req.transaction = tx
        req.status = ClientRequest.Status.EXECUTED
        req.executed_at = timezone.now()
        if req.reviewed_at is None:
            req.reviewed_by = user
            req.reviewed_at = timezone.now()
        req.save(update_fields=[
            "transaction", "status", "executed_at", "reviewed_by", "reviewed_at", "updated_at",
        ])

    if req.kind == ClientRequest.Kind.CONTRIBUTION:
        detail = f"{req.amount:.2f} €, {tx.participations:.4f} participaciones a {tx.nav_price:.4f} €"
    else:
        detail = f"{tx.participations:.4f} participaciones, {tx.amount:.2f} € a {tx.nav_price:.4f} €"
    _notify(
        req, user,
        f"Solicitud {req.reference} ejecutada",
        f"Tu solicitud de {req.get_kind_display().lower()} en {req.fund.name} se ha ejecutado: "
        f"{detail}. Puedes ver el justificante en Mis solicitudes.",
    )
    return req, tx


def cancel_request(request_obj, investor):
    """El propio inversor retira una solicitud que aun no se ha ejecutado."""
    with transaction.atomic():
        req = _lock(request_obj)
        if req.investor_id != investor.pk:
            raise ValidationError("Esta solicitud no es tuya.")
        if req.status != ClientRequest.Status.PENDING:
            raise ValidationError("Solo puedes cancelar solicitudes pendientes.")
        req.status = ClientRequest.Status.CANCELLED
        req.save(update_fields=["status", "updated_at"])
    return req


def summary(queryset):
    """Contadores por estado para las cabeceras de las listas."""
    counts = {value: 0 for value, _ in ClientRequest.Status.choices}
    for row in queryset.order_by().values("status").annotate(total=Count("id")):
        counts[row["status"]] = row["total"]
    return {
        "total": sum(counts.values()),
        "pending": counts[ClientRequest.Status.PENDING],
        "approved": counts[ClientRequest.Status.APPROVED],
        "executed": counts[ClientRequest.Status.EXECUTED],
        "rejected": counts[ClientRequest.Status.REJECTED],
        "cancelled": counts[ClientRequest.Status.CANCELLED],
    }
