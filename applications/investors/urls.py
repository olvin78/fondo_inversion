from django.urls import path
from . import views
from applications.investors.views import buy_participations_view, sell_participations_view

app_name = "investors"

urlpatterns = [
    path("", views.investor_list, name="investor_list"),
    path("create/", views.investor_create, name="investor_create"),
    path("create/check/", views.investor_create_check, name="investor_create_check"),
    path("solicitudes/", views.client_requests, name="client_requests"),
    path("solicitudes/nueva/", views.client_request_create, name="client_request_create"),
    path("solicitudes/<int:pk>/", views.client_request_detail, name="client_request_detail"),
    path("solicitudes/<int:pk>/cancelar/", views.client_request_cancel, name="client_request_cancel"),
    path("solicitudes/<int:pk>/aprobar/", views.client_request_approve, name="client_request_approve"),
    path("solicitudes/<int:pk>/rechazar/", views.client_request_reject, name="client_request_reject"),
    path("solicitudes/<int:pk>/ejecutar/", views.client_request_execute, name="client_request_execute"),
    path("invest/", views.invest, name="invest"),
    path("<int:pk>/", views.investor_detail, name="investor_detail"),
    path("<int:pk>/fiscal/", views.investor_tax_view, name="investor_tax"),
    path("<int:pk>/communicate/", views.communicate_investor, name="communicate_investor"),
    path("<int:pk>/evolution-data/", views.investor_evolution_data, name="investor_evolution_data"),
    path("buy/", buy_participations_view, name="buy_participations"),
    path("sell/", sell_participations_view, name="sell_participations"),

    # 👇 NOTIFICACIONES
    path("communications/", views.communication_list, name="communication_list"),
    path("communications/<int:pk>/reply/", views.communication_reply, name="communication_reply"),
    path("notifications/", views.notification_list, name="notification_list"),
    path("notifications/create/", views.notification_create, name="notification_create"),
    path("notifications/send/", views.notification_send, name="notification_send"),

    path(
        "notifications/create/monthly/",
        views.notification_create_monthly,
        name="notification_create_monthly",
    ),

    path(
        "notifications/create/informative/",
        views.notification_create_informative,
        name="notification_create_info",
    ),
    path(
        "notifications/create/custom/",
        views.notification_create_custom,
        name="notification_create_custom",
    ),
    path(
        "notifications/create/buy/",
        views.notification_create_buy,
        name="notification_create_buy",
    ),
    path(
        "notifications/create/sell/",
        views.notification_create_sell,
        name="notification_create_sell",
    ),

    # 👇 SIEMPRE AL FINAL
    path(
        "notifications/<int:pk>/",
        views.notification_detail,
        name="notification_detail",
    ),

    path("dashboard/", views.dashboard, name="dashboard"),
    path("dashboard-gestor/", views.dashboard_gestor, name="dashboard-gestor"),
    path("dashboard-gestor/sincronizar-ibkr/", views.sync_ibkr_now, name="sync_ibkr_now"),
    path("invitaciones/", views.invitations, name="invitations"),
    path("invitaciones/<int:pk>/", views.invitation_preview, name="invitation_preview"),
    path("invitaciones/<int:pk>/reglamento/<int:page>/", views.invitation_regulation_page, name="invitation_regulation_page"),
    path("invitaciones/<int:pk>/pdf/", views.invitation_pdf, name="invitation_pdf"),
    path("invitaciones/<int:pk>/guardar/", views.invitation_save, name="invitation_save"),
    path("invitaciones/<int:pk>/enviar/", views.invitation_send, name="invitation_send"),
    path("invitaciones/<int:pk>/eliminar/", views.invitation_delete, name="invitation_delete"),
    path("control/", views.control_view, name="control"),
    path("mi-inversion/", views.manager_position, name="manager_position"),
    path("transactions/<int:pk>/anular/", views.transaction_reverse, name="transaction_reverse"),
    path("transactions/", views.transaction_list_full, name="transaction_list_full"),
    path("invest/", views.invest, name="invest"),
    path("convert-honorarios/", views.convert_honorarios_view, name="convert_honorarios"),
]
