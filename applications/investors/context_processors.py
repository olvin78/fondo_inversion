from .models import ClientRequest, Communication


def communication_notifications(request):
    if not request.user.is_authenticated:
        return {}

    data = {}
    investor = getattr(request.user, "investor_profile", None)

    if investor is not None:
        # Comunicaciones no leidas del inversor.
        data["unread_communications_count"] = Communication.objects.filter(
            investor=investor, is_read=False,
        ).count()
        # Solicitudes propias pendientes de revision.
        data["my_pending_requests_count"] = ClientRequest.objects.filter(
            investor=investor, status=ClientRequest.Status.PENDING,
        ).count()

    if request.user.is_staff:
        data["pending_requests_count"] = ClientRequest.objects.filter(
            status=ClientRequest.Status.PENDING,
        ).count()

    return data
