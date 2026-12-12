from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required, user_passes_test
import logging

from django.conf import settings
from django.urls import reverse
from django.template.loader import render_to_string
from django.http import FileResponse, Http404, HttpResponse
from core.decorators import staff_required
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction as db_transaction
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django.views.decorators.cache import never_cache
from django.db.models import F, Sum, Q, DecimalField, ExpressionWrapper
from django.contrib.auth import get_user_model
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from django.core.paginator import Paginator
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from core.utils.decimal import round4
from core.services.email_service import send_email_brevo

from .models import (
    ClientRequest,
    Communication,
    Invitation,
    InvitationSend,
    Investor,
    InvestorFund,
    InvestorFundTransaction,
    Notification,
)
from .forms import ClientRequestForm, InvitationForm
from applications.funds.models import Fund, FundTrade, ValorDiarioFondo, FundPosition
from applications.investors.services.participations import buy_participations, sell_participations
from applications.investors.services.manager_dashboard import (
    build_investor_overview,
    build_manager_dashboard,
    fund_distribution,
    investor_growth_series,
)
from applications.investors.services.manager_position import build_manager_position
from applications.investors.services.ibkr_history import historical_performance
from applications.investors.services.ibkr_status import read_status as read_ibkr_status
from applications.investors.services.ibkr_snapshots import dashboard_snapshots
from applications.investors.services.annual_fee_notice import notice_calendar
from applications.funds.services import fees as fees_service
from applications.investors.services import control as control_service
from applications.investors.services import tax as tax_service
from applications.investors.services import reversals as reversals_service
from applications.investors.services import movements as movements_service
from applications.investors.services import client_file as client_file_service
from applications.investors.services import comm_templates
from applications.investors.services import monthly_statement
from applications.investors.services import period_report
from applications.investors.services import trade_confirmation
from applications.investors.services import welcome_letter
from applications.investors.services.invitation_pdf import build_invitation_pdf, pdf_filename
from applications.investors.services import inbox as inbox_service
from applications.investors.services import orders as orders_service
from applications.investors.services import reports as reports_service
from applications.investors.services import requests as requests_service
from applications.investors.services.orders import order_context
from applications.investors.services.client_file import build_client_file
from applications.investors.services.investor_file import build_investor_file
from .permissions import can_access_investor

User = get_user_model()


def _absolutize_static_urls(request, html):
    static_base = request.build_absolute_uri("/static/")
    return html.replace('src="/static/', f'src="{static_base}')

def is_staff(user):
    return user.is_staff



logger = logging.getLogger(__name__)

@staff_required
def investor_list(request):
    """Listado de inversores con su posicion en el fondo seleccionado."""
    funds = list(Fund.objects.order_by("id"))
    fund = None
    fund_id = request.GET.get("fund")
    if fund_id and fund_id.isdigit():
        fund = next((f for f in funds if f.id == int(fund_id)), None)
    if fund is None and funds:
        fund = funds[0]

    today = timezone.localdate()
    overview = build_investor_overview(fund, request.user, today) if fund else None
    rows = overview.investors if overview else []
    month_start = today.replace(day=1)

    stats = {
        "total": len(rows),
        "active": sum(1 for r in rows if r.participations > 0),
        "aum": round4(sum((r.value for r in rows), Decimal("0"))),
        "invested": round4(sum((r.invested for r in rows if r.invested > 0), Decimal("0"))),
        "new_this_month": sum(1 for r in rows if timezone.localtime(r.investor.created_at).date() >= month_start),
        "incomplete": sum(1 for r in rows if not r.profile_complete),
    }
    stats["avg_ticket"] = round4(stats["invested"] / stats["active"]) if stats["active"] else Decimal("0")

    return render(
        request,
        "investors/investor_list.html",
        {
            "funds": funds,
            "fund": fund,
            "overview": overview,
            "rows": rows,
            "stats": stats,
            "growth_series": investor_growth_series(fund, today) if fund else [],
            "distribution": fund_distribution(rows),
        },
    )


@login_required
def investor_detail(request, pk):
    investor = get_object_or_404(Investor.objects.select_related("user"), pk=pk)
    if not can_access_investor(request.user, investor):
        raise PermissionDenied
    # El gestor que tambien es inversor tiene su pagina personal: no ve su
    # propia ficha de cliente, sino "Mi inversion".
    if request.user.is_staff and investor.user_id == request.user.id:
        return redirect("investors:manager_position")
    if request.user.is_staff:
        return render(request, "investors/investor_file.html", {
            "investor": investor,
            "file": build_investor_file(investor),
        })

    # Vista del propio inversor (services/client_file.py: sin datos internos ni comisiones).
    return render(request, "investors/investor_client.html", {
        "investor": investor,
        "cf": build_client_file(investor),
    })


# ---------------------------------------------------------------------------
# Solicitudes de aportacion / reembolso
# ---------------------------------------------------------------------------

def _attach_nav(rows):
    """Adjunta el ultimo valor publicado de cada fondo a las solicitudes."""
    latest = {}
    for fund_id in {row.fund_id for row in rows}:
        latest[fund_id] = ValorDiarioFondo.objects.filter(fund_id=fund_id).order_by("-fecha", "-id").first()
    for row in rows:
        valuation = latest.get(row.fund_id)
        row.nav_value = valuation.nav if valuation else None
        row.nav_date = valuation.fecha if valuation else None
    return rows


def _error_text(exc):
    if isinstance(exc, ValidationError):
        return exc.messages[0] if getattr(exc, "messages", None) else str(exc)
    return str(exc)


def _redirect_after_action(request, fallback, pk):
    nxt = (request.POST.get("next") or "").strip()
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    return redirect(fallback, pk=pk)


@login_required
def client_requests(request):
    """Lista de solicitudes: el gestor ve las de todos; el inversor, las suyas."""
    status = request.GET.get("status", "").strip()
    if status not in ClientRequest.Status.values:
        status = ""

    if request.user.is_staff:
        base = ClientRequest.objects.select_related("investor__user", "fund", "transaction")
        investor_id = request.GET.get("investor", "").strip()
        if investor_id.isdigit():
            base = base.filter(investor_id=int(investor_id))
        q = request.GET.get("q", "").strip()[:100]
        if q:
            base = base.filter(
                Q(investor__user__first_name__icontains=q)
                | Q(investor__user__last_name__icontains=q)
                | Q(investor__user__username__icontains=q)
                | Q(investor__client_code__icontains=q)
                | Q(fund__name__icontains=q)
            )
        summary = requests_service.summary(base)
        rows = list((base.filter(status=status) if status else base)[:400])
        _attach_nav(rows)
        status_tabs = [{"value": "", "label": "Todas", "count": summary["total"]}]
        status_tabs += [
            {"value": value, "label": label, "count": summary[value.lower()]}
            for value, label in ClientRequest.Status.choices
        ]
        return render(request, "investors/investor_requests.html", {
            "requests": rows,
            "summary": summary,
            "status": status,
            "q": q,
            "status_tabs": status_tabs,
        })

    investor = getattr(request.user, "investor_profile", None)
    if investor is None:
        raise PermissionDenied

    base = ClientRequest.objects.filter(investor=investor).select_related("fund", "transaction")
    summary = requests_service.summary(base)
    rows = list((base.filter(status=status) if status else base)[:200])
    _attach_nav(rows)
    return render(request, "investors/client_requests.html", {
        "investor": investor,
        "requests": rows,
        "summary": summary,
        "status": status,
        "status_choices": ClientRequest.Status.choices,
    })


@login_required
def client_request_create(request):
    """Formulario del inversor para pedir una aportacion o un reembolso."""
    investor = getattr(request.user, "investor_profile", None)
    if investor is None:
        raise PermissionDenied

    kind = request.POST.get("kind") or request.GET.get("kind") or ClientRequest.Kind.CONTRIBUTION
    if kind not in ClientRequest.Kind.values:
        kind = ClientRequest.Kind.CONTRIBUTION
    form = ClientRequestForm(request.POST or None, investor=investor, kind=kind)

    if request.method == "POST" and form.is_valid():
        fund = form.cleaned_data["fund"]
        kind = form.cleaned_data["kind"]
        existing = ClientRequest.objects.filter(
            investor=investor, fund=fund, kind=kind, status=ClientRequest.Status.PENDING,
        ).first()
        if existing:
            messages.info(request, f"Ya tienes una solicitud pendiente ({existing.reference}) para este fondo.")
            return redirect("investors:client_request_detail", pk=existing.pk)

        req = ClientRequest.objects.create(
            investor=investor,
            fund=fund,
            kind=kind,
            amount=form.cleaned_data.get("amount"),
            participations=form.cleaned_data.get("participations"),
            note=(form.cleaned_data.get("note") or "").strip(),
        )
        messages.success(request, f"Solicitud {req.reference} enviada. El gestor la revisará y te avisaremos.")
        return redirect("investors:client_request_detail", pk=req.pk)

    positions = {p.fund_id: p for p in InvestorFund.objects.filter(investor=investor)}
    fund_options = []
    for fund in form.fields["fund"].queryset:
        valuation = requests_service.current_nav(fund)
        position = positions.get(fund.pk)
        fund_options.append({
            "fund": fund,
            "nav": valuation.nav if valuation else None,
            "nav_date": valuation.fecha if valuation else None,
            "participations": position.participations if position else None,
            "value": round4(position.participations * valuation.nav) if position and valuation else None,
        })

    return render(request, "investors/client_request_create.html", {
        "investor": investor,
        "form": form,
        "kind": kind,
        "fund_options": fund_options,
        "fund_options_json": [
            {
                "id": option["fund"].pk,
                "participations": float(option["participations"] or 0),
                "value": float(option["value"] or 0),
                "nav": float(option["nav"] or 0),
            }
            for option in fund_options
        ],
        "has_funds": bool(fund_options),
    })


@login_required
def client_request_detail(request, pk):
    """Detalle y justificante de una solicitud (inversor o gestor)."""
    req = get_object_or_404(
        ClientRequest.objects.select_related("investor__user", "fund", "transaction", "reviewed_by"),
        pk=pk,
    )
    if not can_access_investor(request.user, req.investor):
        raise PermissionDenied

    latest = requests_service.current_nav(req.fund)
    estimate_parts = estimate_amount = entry_fee = None
    if latest and latest.nav:
        if req.is_contribution and req.amount:
            estimate_parts = round4(req.amount / latest.nav)
        elif not req.is_contribution and req.participations:
            estimate_amount = round4(req.participations * latest.nav)
    if req.is_executed and req.is_contribution and req.transaction and req.amount is not None:
        entry_fee = round4(req.amount - req.transaction.amount)

    return render(request, "investors/client_request_detail.html", {
        "r": req,
        "latest": latest,
        "estimate_parts": estimate_parts,
        "estimate_amount": estimate_amount,
        "entry_fee": entry_fee,
        "investor": req.investor,
        "layout": "gestor/layout.html" if request.user.is_staff else "cliente/layout.html",
    })


@login_required
@require_POST
def client_request_cancel(request, pk):
    investor = getattr(request.user, "investor_profile", None)
    if investor is None:
        raise PermissionDenied
    req = get_object_or_404(ClientRequest, pk=pk, investor=investor)
    try:
        requests_service.cancel_request(req, investor)
        messages.success(request, f"Solicitud {req.reference} cancelada.")
    except ValidationError as exc:
        messages.error(request, _error_text(exc))
    return redirect("investors:client_request_detail", pk=req.pk)


@staff_required
@require_POST
def client_request_approve(request, pk):
    req = get_object_or_404(ClientRequest.objects.select_related("investor__user", "fund"), pk=pk)
    try:
        approved = requests_service.approve_request(
            req, request.user, staff_note=(request.POST.get("staff_note") or "").strip(),
        )
        messages.success(request, f"Solicitud {approved.reference} aprobada.")
    except ValidationError as exc:
        messages.error(request, _error_text(exc))
    return _redirect_after_action(request, "investors:client_request_detail", pk)


@staff_required
@require_POST
def client_request_reject(request, pk):
    req = get_object_or_404(ClientRequest.objects.select_related("investor__user", "fund"), pk=pk)
    note = (request.POST.get("staff_note") or "").strip()
    if not note:
        messages.error(request, "Indica el motivo del rechazo para que el inversor lo sepa.")
        return _redirect_after_action(request, "investors:client_request_detail", pk)
    try:
        rejected = requests_service.reject_request(req, request.user, staff_note=note)
        messages.success(request, f"Solicitud {rejected.reference} rechazada.")
    except ValidationError as exc:
        messages.error(request, _error_text(exc))
    return _redirect_after_action(request, "investors:client_request_detail", pk)


@staff_required
@require_POST
def client_request_execute(request, pk):
    req = get_object_or_404(ClientRequest.objects.select_related("investor__user", "fund"), pk=pk)
    try:
        executed, tx = requests_service.execute_request(req, request.user)
        if executed.is_contribution:
            detail = f"{executed.amount:.2f} € · {tx.participations:.4f} participaciones a {tx.nav_price:.4f} €"
        else:
            detail = f"{tx.participations:.4f} participaciones · {tx.amount:.2f} € a {tx.nav_price:.4f} €"
        messages.success(request, f"Solicitud {executed.reference} ejecutada: {detail}.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, f"No se pudo ejecutar: {_error_text(exc)}")
    return _redirect_after_action(request, "investors:client_request_detail", pk)


@login_required
def investor_evolution_data(request, pk):
    investor = get_object_or_404(Investor, pk=pk)
    if not can_access_investor(request.user, investor):
        raise PermissionDenied

    range_key = request.GET.get("range", "30d")
    start_param = request.GET.get("start")
    end_param = request.GET.get("end")
    today = timezone.now().date()

    start_date = None
    end_date = None

    if start_param or end_param:
        try:
            if start_param:
                start_date = datetime.strptime(start_param, "%Y-%m-%d").date()
            if end_param:
                end_date = datetime.strptime(end_param, "%Y-%m-%d").date()
        except ValueError:
            start_date = None
            end_date = None

    if not start_date or not end_date:
        if range_key == "today":
            start_date = today
            end_date = today
        elif range_key == "7d":
            start_date = today - timedelta(days=6)
            end_date = today
        elif range_key == "15d":
            start_date = today - timedelta(days=14)
            end_date = today
        elif range_key == "6m":
            start_date = today - timedelta(days=183)
            end_date = today
        elif range_key == "1y":
            start_date = today - timedelta(days=365)
            end_date = today
        else:
            start_date = today - timedelta(days=30)
            end_date = today

    if start_date > end_date:
        start_date, end_date = end_date, start_date

    positions = investor.fund_positions.select_related("fund")
    funds = [pos.fund for pos in positions]

    fechas_sorted = [start_date + timedelta(days=offset) for offset in range((end_date - start_date).days + 1)]
    totals_by_date = {fecha: Decimal("0.0000") for fecha in fechas_sorted}

    if funds:
        valores_qs = ValorDiarioFondo.objects.filter(
            fund__in=funds,
            fecha__lte=end_date,
        ).order_by("fecha")
    else:
        valores_qs = ValorDiarioFondo.objects.none()

    fund_valores = {}
    for valor in valores_qs:
        fund_valores.setdefault(valor.fund_id, []).append((valor.fecha, valor.nav))

    transactions_qs = investor.fund_transactions.select_related("fund").order_by("created_at")
    fund_txs = {}
    for tx in transactions_qs:
        fund_txs.setdefault(tx.fund_id, []).append({
            "date": tx.created_at.date(),
            "delta": tx.participations if tx.transaction_type in (InvestorFundTransaction.BUY, InvestorFundTransaction.BONUS) else -tx.participations,
        })

    for fund_id in fund_valores.keys():
        nav_series = fund_valores.get(fund_id, [])
        tx_list_sorted = sorted(fund_txs.get(fund_id, []), key=lambda x: x["date"])

        nav_idx = 0
        last_nav = None
        tx_idx = 0
        acumulado = Decimal("0.0000")

        for fecha in fechas_sorted:
            while nav_idx < len(nav_series) and nav_series[nav_idx][0] <= fecha:
                last_nav = nav_series[nav_idx][1]
                nav_idx += 1

            while tx_idx < len(tx_list_sorted) and tx_list_sorted[tx_idx]["date"] <= fecha:
                acumulado += tx_list_sorted[tx_idx]["delta"]
                tx_idx += 1

            if last_nav is None:
                continue

            totals_by_date[fecha] = round4(totals_by_date[fecha] + (acumulado * last_nav))

    invested_by_date = {fecha: Decimal("0.0000") for fecha in fechas_sorted}
    tx_amounts = []
    for tx in transactions_qs:
        if tx.transaction_type in (InvestorFundTransaction.BUY, InvestorFundTransaction.BONUS):
            delta_amount = tx.amount
        elif tx.transaction_type == InvestorFundTransaction.SELL:
            delta_amount = -tx.amount
        else:
            continue
        tx_amounts.append({"date": tx.created_at.date(), "delta": delta_amount})

    tx_amounts_sorted = sorted(tx_amounts, key=lambda x: x["date"])
    amount_idx = 0
    amount_acc = Decimal("0.0000")
    for fecha in fechas_sorted:
        while amount_idx < len(tx_amounts_sorted) and tx_amounts_sorted[amount_idx]["date"] <= fecha:
            amount_acc += tx_amounts_sorted[amount_idx]["delta"]
            amount_idx += 1
        invested_by_date[fecha] = round4(amount_acc)

    chart_labels = [fecha.strftime("%d/%m") for fecha in fechas_sorted]
    chart_data = [float(round4(totals_by_date[fecha])) for fecha in fechas_sorted]
    chart_invested = [round4(invested_by_date[fecha]) for fecha in fechas_sorted]
    chart_profit = [round4(totals_by_date[fecha] - invested_by_date[fecha]) for fecha in fechas_sorted]

    return JsonResponse({
        "labels": chart_labels,
        "data": [float(value) for value in chart_data],
        "invested": [float(value) for value in chart_invested],
        "profit": [float(value) for value in chart_profit],
    })

def current_value(self) -> Decimal:
    latest_valor = self.fund.valores_diarios.order_by("-fecha").first()
    if not latest_valor:
        return Decimal("0.0000")
    return round4(self.participations * latest_valor.nav)

@login_required
def invest(request):
    """
    Invertir en el fondo (de momento: primer fondo).
    Requiere que exista Investor asociado al usuario logueado.
    """
    try:
        investor = Investor.objects.get(user=request.user)
    except Investor.DoesNotExist:
        raise PermissionDenied
    fund = Fund.objects.first()

    if not fund:
        return render(request, "investors/invest.html", {
            "error": "No hay ningún fondo creado todavía."
        })

    if request.method == "POST":
        amount_str = request.POST.get("amount", "").strip()
        try:
            amount = round4(Decimal(amount_str))
        except Exception:
            amount = Decimal("0.0000")

        if amount <= 0:
            return render(request, "investors/invest.html", {
                "fund": fund,
                "error": "El importe debe ser mayor que 0."
            })

        participation_value = round4(fund.participation_value())
        participations = round4(amount / participation_value)

        position, _ = InvestorFund.objects.get_or_create(
            investor=investor,
            fund=fund,
            defaults={"participations": Decimal("0.0000")}
        )


        InvestorFundTransaction.objects.create(
            investor=investor,
            fund=fund,
            amount=amount,
            participations=participations,
            participation_value=participation_value,
            transaction_type="IN"
        )

        # vuelve al detalle del inversor para ver su posición
        return redirect("investors:investor_detail", pk=investor.pk)

    return render(request, "investors/invest.html", {"fund": fund})


def _parse_order_number(value):
    """Convierte un numero del formulario (admite coma decimal). None si no es valido."""
    try:
        number = Decimal(str(value).replace(",", "."))
    except (InvalidOperation, TypeError):
        return None
    return number if number.is_finite() and number > 0 else None


def _parse_valuation(post):
    """Valoracion del dia opcional del formulario de orden. None si no se ha rellenado."""
    raw_ib, raw_bn = post.get("val_ib", "").strip(), post.get("val_binance", "").strip()
    if not raw_ib and not raw_bn:
        return None
    try:
        ib = Decimal((raw_ib or "0").replace(",", "."))
        bn = Decimal((raw_bn or "0").replace(",", "."))
    except InvalidOperation:
        raise ValidationError("El capital de los brókers debe ser un número.")
    if not (ib.is_finite() and bn.is_finite()) or ib < 0 or bn < 0 or ib + bn <= 0:
        raise ValidationError("El capital de los brókers debe ser positivo.")
    return orders_service.TodayValuation(capital_ib=ib, capital_binance=bn, includes_order=post.get("val_includes") == "1")


def _order_view(request, mode):
    """Suscripcion (BUY) o reembolso (SELL) desde el panel del gestor."""
    buy = mode == orders_service.BUY
    url_name = "investors:buy_participations" if buy else "investors:sell_participations"
    if request.method != "POST":
        context = order_context(mode, request.GET.get("investor"), request.GET.get("fund"))
        return render(request, "investors/order_form.html", context)

    investor_id, fund_id = request.POST.get("investor", ""), request.POST.get("fund", "")
    retry_url = f"{reverse(url_name)}?investor={investor_id}&fund={fund_id}"
    quantity = _parse_order_number(request.POST.get("amount" if buy else "participations"))
    nav_price = _parse_order_number(request.POST.get("nav_price"))

    if not (investor_id.isdigit() and fund_id.isdigit()):
        messages.error(request, "Selecciona un inversor y un fondo.")
        return redirect(retry_url)
    try:
        valuation = _parse_valuation(request.POST)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect(retry_url)
    if quantity is None or (valuation is None and nav_price is None):
        what = "El importe" if buy else "Las participaciones"
        messages.error(request, f"{what} y el valor de la participación deben ser números mayores que cero.")
        return redirect(retry_url)

    investor = get_object_or_404(Investor.objects.select_related("user"), pk=investor_id)
    fund = get_object_or_404(Fund, pk=fund_id)
    name = investor.user.get_full_name() or investor.user.username
    try:
        _, nav_used = orders_service.execute_order(
            mode=mode, investor=investor, fund=fund, user=request.user,
            nav_price=nav_price, valuation=valuation,
            amount=quantity if buy else None, participations=None if buy else quantity,
        )
    except InvestorFund.DoesNotExist:
        messages.error(request, f"El inversor no tiene posición en {fund.name}.")
        return redirect(retry_url)
    except (ValueError, ValidationError) as exc:
        detail = exc.messages[0] if isinstance(exc, ValidationError) else str(exc)
        action = "la suscripción" if buy else "el reembolso"
        messages.error(request, f"No se pudo registrar {action}: {detail}")
        return redirect(retry_url)

    extra = f" Valoración de hoy guardada (valor de la participación {nav_used:.4f} €)." if valuation else ""
    if buy:
        messages.success(request, f"Suscripción de {quantity:.2f} € registrada para {name}.{extra}")
    else:
        messages.success(request, f"Reembolso de {quantity:.4f} participaciones registrado para {name}.{extra}")
    return redirect("investors:investor_detail", pk=investor.pk)


@staff_required
def buy_participations_view(request):
    return _order_view(request, orders_service.BUY)


@staff_required
def sell_participations_view(request):
    return _order_view(request, orders_service.SELL)


@login_required
def notification_list(request):
    investor_id = request.GET.get("investor")
    if not request.user.is_staff:
        # El inversor siempre ve sus propios informes.
        own = getattr(request.user, "investor_profile", None)
        if own is None:
            raise PermissionDenied
        investor_id = str(own.pk)

    investor = None
    notifications = Notification.objects.none()

    if investor_id:
        investor = get_object_or_404(Investor, id=investor_id)
        if not can_access_investor(request.user, investor):
            raise PermissionDenied

        notifications = Notification.objects.filter(
            investor=investor
        ).order_by("-created_at")

    if request.user.is_staff:
        return render(request, "investors/report_list.html", {
            "investor": investor,
            "reports": reports_service.report_list(investor),
            "stats": reports_service.report_stats(investor),
            "template_choices": Notification.TEMPLATE_CHOICES,
            "create_options": reports_service.create_options(investor) if investor else [],
        })

    return render(request, "investors/client_reports.html", {
        "investor": investor,
        "reports": reports_service.report_list(investor),
        "create_options": [o for o in reports_service.create_options(investor) if not o["staff_only"]],
        "type_filter": request.GET.get("type", ""),
    })


@login_required
def notification_create(request):
    investor_id = request.GET.get("investor") or request.POST.get("investor_id")

    if not request.user.is_staff:
        investor = getattr(request.user, "investor_profile", None)
        if not investor:
            raise PermissionDenied
        investor_id = investor.id
    elif not investor_id:
        return redirect("investors:investor_list")

    investor = get_object_or_404(Investor, id=investor_id)
    if not can_access_investor(request.user, investor):
        raise PermissionDenied

    if request.method == "POST":
        template_type = request.POST.get("template_type")

        if template_type == "INFO":
            if not request.user.is_staff:
                raise PermissionDenied
            return redirect(
                f"{reverse('investors:notification_create_info')}?investor={investor_id}"
            )

        if template_type == "MONTHLY_REPORT":
            return redirect(
                f"{reverse('investors:notification_create_monthly')}?investor={investor_id}"
            )

        if template_type == "BUY_REPORT":
            return redirect(
                f"{reverse('investors:notification_create_buy')}?investor={investor_id}"
            )

        if template_type == "SELL_REPORT":
            return redirect(
                f"{reverse('investors:notification_create_sell')}?investor={investor_id}"
            )

        if template_type == "CUSTOM":
            return redirect(
                f"{reverse('investors:notification_create_custom')}?investor={investor_id}"
            )

    if request.user.is_staff:
        return render(request, "investors/report_create.html", {
            "investor": investor,
            "options": reports_service.create_options(investor),
            "selected": request.GET.get("type", ""),
        })

    # El inversor elige el tipo de informe desde su pagina de informes.
    return redirect(f"{reverse('investors:notification_list')}?investor={investor_id}")


@login_required
def notification_detail(request, pk):
    notification = get_object_or_404(Notification, pk=pk)
    investor = notification.investor
    if investor is None:
        if not request.user.is_staff and not request.user.is_superuser:
            raise PermissionDenied
    elif not can_access_investor(request.user, investor):
        raise PermissionDenied
    position = investor.get_first_fund_position() if investor else None

    context = {
        "notification": notification,
        "investor": investor,
        "fund": position.fund if position else None,
        "participations": position.participations if position else 0,
        "created_at": notification.created_at,
    }

    return render(request, "investors/notifications_detail.html", context)


@login_required
def notification_send(request):
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    notification_id = request.POST.get("notification_id")
    send_to_email = (request.POST.get("send_email") or "").strip()

    if not notification_id or not send_to_email:
        return JsonResponse({"error": "missing_fields"}, status=400)

    try:
        validate_email(send_to_email)
    except ValidationError:
        return JsonResponse({"error": "invalid_email"}, status=400)

    notification = get_object_or_404(Notification, pk=notification_id)
    investor = notification.investor
    if investor is None:
        if not request.user.is_staff and not request.user.is_superuser:
            raise PermissionDenied
    elif not can_access_investor(request.user, investor):
        raise PermissionDenied

    # Un inversor solo puede enviarse sus informes a su propio email: si no,
    # la web serviria para mandar sus datos (o correo no deseado) a cualquiera.
    if not request.user.is_staff:
        own_email = (request.user.email or "").strip()
        if not own_email:
            return JsonResponse({"error": "no_email"}, status=400)
        if send_to_email.lower() != own_email.lower():
            return JsonResponse({"error": "only_own_email"}, status=403)

    try:
        html_email = _absolutize_static_urls(request, notification.content)
        send_email_brevo(
            to=[send_to_email],
            subject=notification.title,
            html_content=html_email,
            text_content=notification.title,
            reply_to=getattr(investor.user, "email", "") if investor else None,
        )
    except Exception as exc:
        notification.status = "ERROR"
        notification.save(update_fields=["status"])
        logger.exception("No se pudo enviar el aviso %s", notification.pk)
        payload = {"error": "send_failed"}
        if request.user.is_staff:
            payload["detail"] = str(exc)  # solo el gestor ve el detalle tecnico
        return JsonResponse(payload, status=400)

    notification.status = "SENT"
    notification.save(update_fields=["status"])
    return JsonResponse({"ok": True})




@login_required
def notification_create_monthly(request):
    investor_id = request.GET.get("investor") or request.POST.get("investor_id")

    if not request.user.is_staff:
        investor_profile = getattr(request.user, "investor_profile", None)
        if not investor_profile:
            raise PermissionDenied
        investor_id = investor_profile.id

    investor = get_object_or_404(Investor, id=investor_id)
    if not can_access_investor(request.user, investor):
        raise PermissionDenied
    investor_display_name = investor.user.get_full_name() or investor.user.username

    # Mes del extracto (?month=AAAA-MM); por defecto, el mes actual.
    today = timezone.localdate()
    year, month = today.year, today.month
    month_param = request.GET.get("month") or request.POST.get("month") or ""
    try:
        y, mth = (int(x) for x in month_param.split("-"))
        if date(y, mth, 1) <= today:
            year, month = y, mth
    except ValueError:
        pass
    statement = monthly_statement.build_monthly_statement(investor, year, month, today)

    context = {
        "investor": investor,
        "investor_display_name": investor_display_name,
        "st": statement,
        "months": monthly_statement.available_months(investor, today),
    }

    if request.method == "POST" and request.POST.get("action") in {"save", "send"}:
        html = render_to_string("investors/report_monthly_doc.html", context)
        action = request.POST.get("action")
        status = "SENT" if action == "send" else "DRAFT"
        send_to_email = (request.POST.get("send_email") or "").strip()

        notification = Notification.objects.create(
            investor=investor,
            title=f"Extracto mensual · {statement.label}",
            template="MONTHLY",
            content=html,
            status=status,
        )

        if action == "send":
            if not send_to_email:
                messages.error(request, "Debes indicar un correo para enviar el informe.")
                notification.status = "DRAFT"
                notification.save(update_fields=["status"])
                return redirect(request.path + f"?investor={investor.id}&month={year}-{month:02d}")
            try:
                validate_email(send_to_email)
            except ValidationError:
                messages.error(request, "El correo indicado no es valido.")
                notification.status = "DRAFT"
                notification.save(update_fields=["status"])
                return redirect(request.path + f"?investor={investor.id}&month={year}-{month:02d}")

            # El inversor solo puede enviarse el informe a su propio email.
            if not request.user.is_staff and send_to_email.lower() != (request.user.email or "").strip().lower():
                messages.error(request, "Solo puedes enviarte el informe a tu email registrado. El informe se ha guardado.")
                notification.status = "DRAFT"
                notification.save(update_fields=["status"])
                return redirect(f"{reverse('investors:notification_list')}?investor={investor.id}")

            try:
                html_email = _absolutize_static_urls(request, html)
                send_email_brevo(
                    to=[send_to_email],
                    subject=f"Extracto mensual FondoCapital · {statement.label}",
                    html_content=html_email,
                    text_content=f"Extracto mensual FondoCapital · {statement.label}",
                    reply_to=getattr(investor.user, "email", "") or None,
                )
            except Exception as exc:
                notification.status = "ERROR"
                notification.save(update_fields=["status"])
                logger.exception("No se pudo enviar el informe mensual %s", notification.pk)
                detail = f" {exc}" if request.user.is_staff else ""  # el detalle tecnico solo para el gestor
                messages.error(request, f"El informe se guardó, pero no se pudo enviar por correo.{detail}")
                return redirect(request.path + f"?investor={investor.id}&month={year}-{month:02d}")
            messages.success(request, "Informe enviado correctamente.")
        else:
            messages.success(request, "Informe guardado en el historial del inversor." if request.user.is_staff else "Informe guardado en tus informes.")

        return redirect(f"{reverse('investors:notification_list')}?investor={investor.id}")

    context["layout"] = "gestor/layout.html" if request.user.is_staff else "cliente/layout.html"
    return render(request, "investors/report_monthly.html", context)




def _parse_day(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


@login_required
def notification_create_custom(request):
    """Informe personalizado entre dos fechas (services/period_report.py). Gestor o el propio inversor."""
    if request.user.is_staff:
        investor = get_object_or_404(Investor.objects.select_related("user"),
                                     id=request.GET.get("investor") or request.POST.get("investor_id"))
    else:
        investor = getattr(request.user, "investor_profile", None)
        if investor is None:
            raise PermissionDenied

    today = timezone.localdate()
    default_start, default_end = period_report.default_range(investor, today)
    start = _parse_day(request.GET.get("start") or request.POST.get("start")) or default_start
    end = _parse_day(request.GET.get("end") or request.POST.get("end")) or default_end
    end = min(end, today)
    report = period_report.build_period_report(investor, start, end)
    name = investor.user.get_full_name() or investor.user.username
    doc_context = {
        "investor": investor, "investor_display_name": name, "r": report, "issued": today,
        "chart": monthly_statement.nav_chart(report.main_fund, start, end),
        "document_id": f"FC-IP-{investor.client_code or investor.pk}-{start:%Y%m%d}-{end:%Y%m%d}",
    }
    list_url = f"{reverse('investors:notification_list')}?investor={investor.id}"

    if request.method == "POST" and request.POST.get("action") in {"save", "send"}:
        html = render_to_string("investors/report_period_doc.html", doc_context)
        title = f"Informe personalizado {report.start:%d/%m/%Y} – {report.end:%d/%m/%Y}"
        notification = Notification.objects.create(investor=investor, title=title, template="CUSTOM",
                                                   content=html, status="DRAFT")
        if request.POST.get("action") == "save":
            messages.success(request, "Informe guardado.")
            return redirect(list_url)

        to = (request.POST.get("send_email") or "").strip()
        if not request.user.is_staff:
            to = (request.user.email or "").strip()  # el inversor solo a su email registrado
        try:
            validate_email(to)
        except ValidationError:
            messages.error(request, "El informe se guardó, pero el correo no es válido." if request.user.is_staff
                           else "El informe se guardó. Añade tu email en Mi perfil para recibirlo por correo.")
            return redirect(list_url)
        try:
            send_email_brevo(to=[to], subject=title, html_content=_absolutize_static_urls(request, html),
                             text_content=title, reply_to=investor.user.email or None)
        except Exception as exc:
            notification.status = "ERROR"
            notification.save(update_fields=["status"])
            logger.exception("No se pudo enviar el informe personalizado %s", notification.pk)
            detail = f" {exc}" if request.user.is_staff else ""
            messages.error(request, f"El informe se guardó, pero no se pudo enviar por correo.{detail}")
            return redirect(list_url)
        notification.status = "SENT"
        notification.save(update_fields=["status"])
        messages.success(request, f"Informe enviado a {to}.")
        return redirect(list_url)

    return render(request, "investors/report_period.html", {
        **doc_context,
        "layout": "gestor/layout.html" if request.user.is_staff else "cliente/layout.html",
        "presets": period_report.presets(investor, today),
        "today": today,
        "list_url": list_url,
    })


@staff_required
def notification_create_informative(request):
    """Carta de bienvenida al inversor (con foto y firma del gestor)."""
    investor = get_object_or_404(
        Investor.objects.select_related("user"),
        id=request.GET.get("investor") or request.POST.get("investor_id"),
    )
    investor_display_name = investor.user.get_full_name() or investor.user.username
    back_url = request.GET.get("next") or request.POST.get("next") or ""
    if not url_has_allowed_host_and_scheme(back_url, allowed_hosts={request.get_host()}):
        back_url = reverse("investors:communicate_investor", args=[investor.pk])

    dashboard_path = reverse("investors:dashboard")
    portal_url = f"{settings.SITE_URL}{dashboard_path}" if settings.SITE_URL else request.build_absolute_uri(dashboard_path)
    letter = welcome_letter.build_welcome_letter(investor, portal_url=portal_url)
    context = {
        "investor": investor,
        "investor_display_name": investor_display_name,
        "w": letter,
        "back_url": back_url,
    }

    if request.method == "POST" and request.POST.get("action") in {"save", "send"}:
        html = render_to_string("investors/report_welcome_doc.html", context)
        action = request.POST.get("action")
        send_to_email = (request.POST.get("send_email") or "").strip()
        notification = Notification.objects.create(
            investor=investor, title="Carta de bienvenida", template="WELCOME", content=html,
            status="SENT" if action == "send" else "DRAFT",
        )
        if action == "send":
            try:
                validate_email(send_to_email)
            except ValidationError:
                notification.status = "DRAFT"
                notification.save(update_fields=["status"])
                messages.error(request, "Indica un correo válido. La carta se ha guardado sin enviar.")
                return redirect(f"{request.path}?investor={investor.pk}&next={back_url}")
            try:
                send_email_brevo(
                    to=[send_to_email],
                    subject=f"Bienvenido/a a FondoCapital, {letter.first_name}",
                    html_content=_absolutize_static_urls(request, html),
                    text_content=f"Bienvenido/a a FondoCapital, {letter.first_name}",
                    reply_to=getattr(request.user, "email", "") or None,
                )
            except Exception as exc:
                notification.status = "ERROR"
                notification.save(update_fields=["status"])
                logger.exception("No se pudo enviar la carta de bienvenida %s", notification.pk)
                messages.error(request, f"La carta se guardó, pero no se pudo enviar por correo. {exc}")
                return redirect(f"{request.path}?investor={investor.pk}&next={back_url}")
            messages.success(request, f"Carta de bienvenida enviada a {send_to_email}. También está en sus informes.")
        else:
            messages.success(request, f"Carta de bienvenida guardada: {investor_display_name} la verá en sus informes.")
        return redirect(back_url)

    return render(request, "investors/report_welcome.html", context)


@login_required
def notification_create_buy(request):
    return _trade_report(request, InvestorFundTransaction.BUY)


@login_required
def notification_create_sell(request):
    return _trade_report(request, InvestorFundTransaction.SELL)


def _trade_report(request, kind):
    """Confirmacion de una compra o venta (misma plantilla que el extracto mensual)."""
    investor_id = request.GET.get("investor") or request.POST.get("investor_id")
    if not request.user.is_staff:
        investor_profile = getattr(request.user, "investor_profile", None)
        if not investor_profile:
            raise PermissionDenied
        investor_id = investor_profile.id

    investor = get_object_or_404(Investor, id=investor_id)
    if not can_access_investor(request.user, investor):
        raise PermissionDenied
    investor_display_name = investor.user.get_full_name() or investor.user.username

    ops = trade_confirmation.operations(investor, kind)
    tx_id = request.GET.get("tx_id") or request.POST.get("tx_id")
    tx_date = _parse_day(request.GET.get("tx_date"))
    selected = None
    if tx_id:
        selected = next((op for op in ops if str(op.pk) == str(tx_id)), None)
    elif tx_date:
        selected = next((op for op in ops if timezone.localtime(op.created_at).date() == tx_date), None)
    if selected is None and ops and not (tx_id and request.method == "POST"):
        selected = ops[0]

    confirmation = trade_confirmation.build_trade_confirmation(selected) if selected else None
    meta = trade_confirmation.KINDS[kind]
    context = {
        "investor": investor,
        "investor_display_name": investor_display_name,
        "c": confirmation,
        "kind": kind,
        "meta": meta,
        "ops": ops,
        "reversed_ids": set(InvestorFundTransaction.objects.filter(
            reversal_of__in=[op.pk for op in ops]).values_list("reversal_of_id", flat=True)),
    }
    back = request.path + f"?investor={investor.id}" + (f"&tx_id={selected.pk}" if selected else "")

    if request.method == "POST" and request.POST.get("action") in {"save", "send"}:
        if confirmation is None:
            messages.error(request, "No hay ninguna operación para generar el reporte.")
            return redirect(back)

        html = render_to_string("investors/report_trade_doc.html", context)
        action = request.POST.get("action")
        send_to_email = (request.POST.get("send_email") or "").strip()
        title = f"{meta['title']} · {confirmation.day:%d/%m/%Y}"
        notification = Notification.objects.create(
            investor=investor, title=title, template=meta["code"], content=html,
            status="SENT" if action == "send" else "DRAFT",
        )

        if action == "send":
            error = None
            try:
                validate_email(send_to_email)
            except ValidationError:
                error = "Indica un correo válido para enviar el reporte."
            if not error and not request.user.is_staff and send_to_email.lower() != (request.user.email or "").strip().lower():
                error = "Solo puedes enviarte el reporte a tu email registrado. El reporte se ha guardado."
            if error:
                notification.status = "DRAFT"
                notification.save(update_fields=["status"])
                messages.error(request, error)
                return redirect(back)
            try:
                send_email_brevo(
                    to=[send_to_email],
                    subject=f"{title} · FondoCapital",
                    html_content=_absolutize_static_urls(request, html),
                    text_content=f"{title} · FondoCapital",
                    reply_to=getattr(investor.user, "email", "") or None,
                )
            except Exception as exc:
                notification.status = "ERROR"
                notification.save(update_fields=["status"])
                logger.exception("No se pudo enviar el reporte %s", notification.pk)
                detail = f" {exc}" if request.user.is_staff else ""
                messages.error(request, f"El reporte se guardó, pero no se pudo enviar por correo.{detail}")
                return redirect(back)
            messages.success(request, "Reporte enviado correctamente.")
        else:
            messages.success(request, "Reporte guardado en el historial del inversor." if request.user.is_staff else "Reporte guardado en tus informes.")
        return redirect(f"{reverse('investors:notification_list')}?investor={investor.id}")

    context["layout"] = "gestor/layout.html" if request.user.is_staff else "cliente/layout.html"
    return render(request, "investors/report_trade.html", context)


@login_required
def dashboard(request):
    """
    Alias heredado del panel del inversor.

    El panel real vive ahora en dos sitios:
    - Inversor: su propia ficha (investor_detail).
    - Gestor: Mi inversion (manager_position).
    """
    if not request.user.is_staff:
        inversor, _ = Investor.objects.get_or_create(user=request.user)
        return redirect("investors:investor_detail", pk=inversor.pk)

    investor_id = request.GET.get("investor")
    if investor_id and str(investor_id).isdigit():
        inversor = get_object_or_404(Investor, id=investor_id)
        return redirect("investors:investor_detail", pk=inversor.pk)

    return redirect("investors:manager_position")


@staff_required
def convert_honorarios_view(request):
    if request.method != "POST":
        return JsonResponse({"success": False, "error": "Método no permitido"}, status=405)

    investor_id = request.POST.get("investor_id")
    if not investor_id:
        return JsonResponse({"success": False, "error": "Inversor requerido"}, status=400)

    investor = get_object_or_404(Investor, id=investor_id)

    fund = Fund.objects.filter(is_open=True).first() or Fund.objects.first()
    if not fund:
        return JsonResponse({"success": False, "error": "No hay fondos disponibles"}, status=400)

    valor_diario = ValorDiarioFondo.objects.filter(fund=fund).order_by("-fecha").first()
    nav_actual = valor_diario.nav if valor_diario else fund.current_nav()
    nav_actual = round4(nav_actual)

    if nav_actual <= 0:
        return JsonResponse({"success": False, "error": "NAV actual inválido"}, status=400)

    honorarios_qs = InvestorFundTransaction.objects.filter(
        investor=investor,
        reference__icontains="Comisión",
    )
    honorarios = honorarios_qs.aggregate(total=Sum("amount"))["total"] or Decimal("0.0000")
    honorarios = round4(honorarios)

    if honorarios <= 0:
        return JsonResponse({"success": False, "error": "Sin honorarios para convertir"}, status=400)

    participations = round4(honorarios / nav_actual)

    with db_transaction.atomic():
        InvestorFundTransaction.objects.create(
            investor=investor,
            fund=fund,
            transaction_type=InvestorFundTransaction.BONUS,
            participations=participations,
            nav_price=nav_actual,
            reference=f"Conversión honorarios - {request.user.username}",
        )

        honorarios_qs.update(reference="Honorarios convertidos")

    return JsonResponse({"success": True})

@staff_required
def transaction_list_full(request):
    """Libro de movimientos de inversores con filtros, totales y exportacion."""
    today = timezone.localdate()
    filters = movements_service.parse_filters(request.GET)
    qs = movements_service.filtered_queryset(filters, today)

    if request.GET.get("export") == "pdf":
        from applications.investors.services.movements_pdf import build_movements_pdf

        response = HttpResponse(build_movements_pdf(qs, filters), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="FondoCapital-Movimientos-{today:%Y%m%d}.pdf"'
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    query.pop("export", None)

    return render(request, "investors/transaction_list.html", {
        "filters": filters,
        "summary": movements_service.summarize(qs),
        "page": page,
        "rows": movements_service.decorate(page.object_list),
        "funds": Fund.objects.order_by("name"),
        "filter_investor": Investor.objects.select_related("user").filter(pk=filters.investor).first() if filters.investor else None,
        "type_choices": movements_service.TYPE_CHOICES,
        "period_choices": movements_service.PERIOD_CHOICES,
        "querystring": query.urlencode(),
    })


@staff_required
@require_POST
def sync_ibkr_now(request):
    """Solicita una descarga de solo lectura sin esperar a IBKR."""
    from applications.investors.tasks import sync_ibkr_flex

    try:
        sync_ibkr_flex.delay()
    except Exception:
        logger.error("No se pudo enviar la sincronización IBKR a Celery")
        messages.error(request, "No se pudo iniciar la sincronización de IBKR. Comprueba Redis y Celery.")
    else:
        messages.success(request, "Sincronización de IBKR solicitada. Recarga el panel en unos momentos para ver el resultado.")
    url = reverse("investors:dashboard-gestor")
    fund_id = request.POST.get("fund", "")
    if fund_id.isdigit():
        url += f"?fund={fund_id}"
    return redirect(url)


def _invitation_letter_context(invitation):
    allocation = []
    if invitation.fund_id:
        allocation = list(
            invitation.fund.diversification.filter(
                is_active=True, percentage__gt=0, percentage__lte=100,
            ).order_by("-percentage", "product_type")
        )
    return {
        "invitation": invitation,
        "invitation_allocation": allocation,
        "invitation_fee_calendar": notice_calendar(invitation.fund),
    }


def _invitation_regulation_pages(invitation):
    if not invitation.fund_id or invitation.fund.slug != "fondo-capital":
        return []
    directory = settings.BASE_DIR / ".local" / "invitations" / "nor-01"
    pages = [directory / f"page-{number}.png" for number in range(1, 4)]
    return pages if all(page.is_file() for page in pages) else []


@staff_required
def invitation_preview(request, pk):
    invitation = get_object_or_404(Invitation.objects.select_related("fund"), pk=pk)
    pages = _invitation_regulation_pages(invitation)
    return render(request, "investors/invitation_preview.html", {
        **_invitation_letter_context(invitation),
        "regulation_pages": [
            {"number": index + 2, "url": reverse("investors:invitation_regulation_page", args=[pk, index])}
            for index in range(1, len(pages) + 1)
        ],
        "invitation_page_count": 2 + len(pages),
    })


@staff_required
@require_GET
@never_cache
def invitation_regulation_page(request, pk, page):
    invitation = get_object_or_404(Invitation.objects.select_related("fund"), pk=pk)
    pages = _invitation_regulation_pages(invitation)
    if not 1 <= page <= len(pages):
        raise Http404
    try:
        image = pages[page - 1].open("rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    return FileResponse(image, content_type="image/png")


@staff_required
@require_GET
@never_cache
def invitation_pdf(request, pk):
    """Descarga el mismo PDF que se adjunta al enviar la invitación."""
    invitation = get_object_or_404(Invitation.objects.select_related("fund"), pk=pk)
    try:
        pdf = build_invitation_pdf(
            invitation,
            context=_invitation_letter_context(invitation),
            regulation_pages=_invitation_regulation_pages(invitation),
        )
    except Exception:
        logger.exception("No se pudo generar el PDF de la invitación %s", pk)
        messages.error(request, "No se pudo generar el PDF de la invitación.")
        return redirect("investors:invitation_preview", pk=pk)

    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{pdf_filename(invitation)}"'
    return response


@staff_required
@require_POST
def invitation_save(request, pk):
    with db_transaction.atomic():
        invitation = get_object_or_404(Invitation.objects.select_for_update(), pk=pk)
        if invitation.sent_at:
            messages.info(request, "Esta invitación ya está registrada como enviada.")
        elif request.POST.get("action") == "draft":
            invitation.saved_at = None
            invitation.save(update_fields=["saved_at"])
            messages.success(request, "La invitación ha vuelto a borrador.")
        elif request.POST.get("action") == "save":
            if invitation.is_draft:
                invitation.saved_at = timezone.now()
                invitation.save(update_fields=["saved_at"])
            messages.success(request, "Invitación guardada. No se ha enviado ningún correo.")
        else:
            messages.error(request, "No se reconoce la acción solicitada.")
    return redirect("investors:invitation_preview", pk=pk)


@staff_required
@require_http_methods(["GET", "POST"])
def invitation_delete(request, pk):
    invitation = get_object_or_404(Invitation, pk=pk)
    if request.method == "GET" or request.POST.get("confirm") != "yes":
        return render(request, "investors/invitation_confirm_delete.html", {"invitation": invitation})

    with db_transaction.atomic():
        invitation = get_object_or_404(Invitation.objects.select_for_update(), pk=pk)
        first_name = invitation.first_name
        invitation.delete()
    messages.success(request, f"Invitación de {first_name} eliminada.")
    return redirect("investors:invitations")


@staff_required
@require_POST
def invitation_send(request, pk):
    with db_transaction.atomic():
        invitation = get_object_or_404(Invitation.objects.select_for_update(), pk=pk)
        recipient = request.POST.get("email", "").strip()
        try:
            validate_email(recipient)
        except ValidationError:
            messages.error(request, "La invitación necesita un correo válido antes de enviarla.")
            return redirect("investors:invitation_preview", pk=pk)
        letter_context = _invitation_letter_context(invitation)
        try:
            pdf = build_invitation_pdf(
                invitation,
                context=letter_context,
                regulation_pages=_invitation_regulation_pages(invitation),
            )
        except Exception:
            logger.exception("No se pudo generar el PDF de la invitación %s", pk)
            messages.error(request, "No se pudo preparar el PDF de la invitación. No se ha enviado ningún correo.")
            return redirect("investors:invitation_preview", pk=pk)
        site_url = settings.SITE_URL or request.build_absolute_uri("/").rstrip("/")
        email_context = {**letter_context, "site_url": site_url}
        html = render_to_string("investors/email/invitation.html", email_context, request=request)
        text = render_to_string("investors/email/invitation.txt", email_context, request=request)
        try:
            send_email_brevo(
                to=[recipient],
                subject=f"Una invitación personal · {invitation.fund.name if invitation.fund else 'FondoCapital'}",
                html_content=html,
                text_content=text,
                reply_to=request.user.email or None,
                attachments=[(pdf_filename(invitation), pdf)],
            )
        except Exception:
            logger.error("No se pudo confirmar el envío de la invitación %s", pk)
            messages.error(request, "No se pudo confirmar el envío. La invitación se conserva; comprueba el proveedor antes de volver a intentarlo.")
            return redirect("investors:invitation_preview", pk=pk)
        invitation.sent_at = timezone.now()
        invitation.email = recipient
        invitation.save(update_fields=["sent_at", "email"])
        InvitationSend.objects.create(
            invitation=invitation, email=recipient, sent_by=request.user,
        )
    messages.success(request, f"Invitación aceptada para envío a {recipient}.")
    return redirect("investors:invitation_preview", pk=pk)


@staff_required
def invitations(request):
    form = InvitationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        invitation = form.save(commit=False)
        invitation.created_by = request.user
        invitation.save()
        messages.success(request, "Borrador guardado. No se ha enviado ninguna invitación.")
        return redirect("investors:invitations")

    query = request.GET.get("q", "").strip()[:100]
    purpose = request.GET.get("purpose", "")
    invitations_qs = Invitation.objects.select_related("created_by", "fund")
    if query:
        invitations_qs = invitations_qs.filter(Q(first_name__icontains=query) | Q(email__icontains=query))
    if purpose in dict(Invitation.PURPOSES):
        invitations_qs = invitations_qs.filter(purpose=purpose)
    return render(request, "investors/invitations.html", {
        "form": form,
        "page": Paginator(invitations_qs, 12).get_page(request.GET.get("page")),
        "query": query,
        "purpose": purpose,
        "purposes": Invitation.PURPOSES,
        "total_invitations": Invitation.objects.count(),
    })


@staff_required
def dashboard_gestor(request):
    funds = list(Fund.objects.order_by("id"))
    fund = None
    fund_id = request.GET.get("fund")
    if fund_id and fund_id.isdigit():
        fund = next((f for f in funds if f.id == int(fund_id)), None)
    if fund is None and funds:
        fund = funds[0]

    dashboard = (
        build_manager_dashboard(fund, request.user, timezone.localdate())
        if fund
        else None
    )

    return render(
        request,
        "investors/dashboard-gestor.html",
        {
            "funds": funds,
            "fund": fund,
            "dash": dashboard,
            "ibkr_history": historical_performance(fund),
            "ibkr_status": read_ibkr_status(),
            "ibkr_snapshots": dashboard_snapshots(),
            "fees": fees_service.fee_summary(fund) if fund else None,
            "accrual": {k: float(v) for k, v in fees_service.accrual_inputs(fund).items()} if fund else None,
        },
    )


@staff_required
def manager_position(request):
    """Posición personal del gestor como inversor."""
    funds = list(Fund.objects.order_by("id"))
    fund_id = request.GET.get("fund")
    fund = next((f for f in funds if str(f.id) == fund_id), None)
    if fund is None and funds:
        fund = funds[0]
    investor, _ = Investor.objects.get_or_create(user=request.user)
    return render(
        request,
        "investors/manager_position.html",
        {"funds": funds, "fund": fund, "investor": investor,
         "pos": build_manager_position(fund, investor) if fund else None},
    )


@staff_required
def investor_create(request):
    form = InvestorCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        investor = form.save()
        name = investor.user.get_full_name()
        if request.POST.get("next") == "subscribe":
            messages.success(request, f"Inversor {name} creado. Registra ahora su primera suscripción.")
            return redirect(f"{reverse('investors:buy_participations')}?investor={investor.pk}")
        messages.success(request, f"Inversor {name} creado con éxito ({investor.client_code}).")
        return redirect("investors:investor_detail", pk=investor.pk)
    return render(request, "investors/investor_form.html", {"form": form})


@staff_required
@require_GET
def investor_create_check(request):
    """Comprobacion en vivo del alta: solo responde si email/documento estan libres."""
    email = (request.GET.get("email") or "").strip()
    doc = normalize_document_id(request.GET.get("doc"))
    data = {}
    if email:
        data["email_taken"] = User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).exists()
    if doc:
        data["doc_error"] = document_id_error(doc)
        data["doc_taken"] = Investor.objects.filter(document_id__iexact=doc).exists()
    return JsonResponse(data)


from .forms import CommunicationForm, InvestorCreateForm, document_id_error, normalize_document_id


@staff_required
def communicate_investor(request, pk):
    """Nueva comunicacion del gestor a un inversor: plantillas, historial y vista previa."""
    investor = get_object_or_404(Investor.objects.select_related("user"), pk=pk)
    if request.method == "POST":
        form = CommunicationForm(request.POST, request.FILES)
        if form.is_valid():
            comm = form.save(commit=False)
            comm.investor = investor
            comm.sender = request.user
            comm.save()
            messages.success(request, f"Comunicación {comm.identifier} enviada a {investor.user.get_full_name() or investor.user.username}.")
            return redirect(f"{reverse('investors:communication_list')}?c={comm.pk}")
        messages.error(request, "Revisa los campos marcados.")
    else:
        form = CommunicationForm(initial={"category": "INFO"})

    investor_file = build_investor_file(investor)
    return render(request, "investors/communicate.html", {
        "investor": investor,
        "file": investor_file,
        "form": form,
        "templates": comm_templates.render_templates(investor, investor_file, request.user),
        "attachment_hint": "PDF, JPG, PNG, DOCX o XLSX · máx. 10 MB",
        "last_welcome": Notification.objects.filter(investor=investor, template="WELCOME").order_by("-created_at").first(),
    })


@login_required
def communication_list(request):
    if request.user.is_staff:
        return _manager_inbox(request)

    return _client_inbox(request)


def _client_inbox(request):
    """Mensajes del inversor con el gestor: lista, conversacion abierta y nuevo mensaje."""
    investor = getattr(request.user, "investor_profile", None)
    if investor is None:
        raise PermissionDenied

    new_form = CommunicationForm(initial={"category": "GENERAL"})
    if request.method == "POST":
        new_form = CommunicationForm(request.POST, request.FILES)
        if new_form.is_valid():
            comm = new_form.save(commit=False)
            comm.investor = investor
            comm.sender = request.user
            comm.save()
            messages.success(request, "Mensaje enviado. Te responderemos lo antes posible.")
            return redirect(f"{reverse('investors:communication_list')}?c={comm.pk}")

    q = request.GET.get("q", "").strip()[:100]
    category = request.GET.get("category", "").strip()
    has_reply = request.GET.get("has_reply", "").strip()
    threads = client_file_service.client_threads(investor, q=q, category=category, has_reply=has_reply)
    for t in threads:
        t.unread = client_file_service.unread_in(t)

    selected = None
    selected_id = request.GET.get("c", "")
    if selected_id.isdigit():
        selected = next((t for t in threads if t.root.pk == int(selected_id)), None)
    if selected is None and threads and request.method != "POST":
        selected = threads[0]
    if selected is not None and selected.unread:
        # Al abrir la conversacion, los mensajes del gestor quedan leidos.
        Communication.objects.filter(pk__in=[m.pk for m in selected.messages if m.sender.is_staff], is_read=False).update(is_read=True)

    query = request.GET.copy()
    query.pop("c", None)
    return render(request, "investors/client_inbox.html", {
        "investor": investor,
        "threads": threads,
        "selected": selected,
        "q": q,
        "category": category,
        "has_reply": has_reply,
        "category_choices": Communication.CATEGORY_CHOICES,
        "new_form": new_form,
        "open_new": request.method == "POST" or request.GET.get("nuevo") == "1",
        "querystring": query.urlencode(),
    })


def _manager_inbox(request):
    """Bandeja del gestor: hilos con inversores, filtros y respuesta en linea."""
    q = request.GET.get("q", "").strip()[:100]
    category = request.GET.get("category", "").strip()
    status = request.GET.get("status", "").strip()

    all_threads = inbox_service.build_threads(q=q, category=category)
    summary = inbox_service.summarize(all_threads, timezone.localdate())
    threads = [t for t in all_threads if not status or t.status == status]

    selected = None
    selected_id = request.GET.get("c", "")
    if selected_id.isdigit():
        selected = next((t for t in all_threads if t.root.pk == int(selected_id)), None)
    if selected is None and threads:
        selected = threads[0]

    query = request.GET.copy()
    query.pop("c", None)

    return render(request, "investors/communication_inbox.html", {
        "threads": threads,
        "selected": selected,
        "summary": summary,
        "q": q,
        "category": category,
        "status": status,
        "status_choices": inbox_service.STATUS_CHOICES,
        "category_choices": Communication.CATEGORY_CHOICES,
        "investors": Investor.objects.select_related("user").order_by("user__first_name", "user__username"),
        "querystring": query.urlencode(),
    })


@login_required
def communication_reply(request, pk):
    """Respuesta a una conversacion. Gestor e inversor responden en linea desde su bandeja."""
    parent_comm = get_object_or_404(Communication, pk=pk)
    # Solo el inversor de la conversacion o el gestor pueden responder.
    if not request.user.is_staff and parent_comm.investor.user != request.user:
        raise PermissionDenied

    inbox_url = f"{reverse('investors:communication_list')}?c={parent_comm.pk}"
    if request.method != "POST":
        return redirect(inbox_url)

    form = CommunicationForm(request.POST, request.FILES)
    if not form.is_valid():
        for errors in form.errors.values():
            messages.error(request, f"No se envió la respuesta: {errors[0]}")
        return redirect(inbox_url)

    reply = form.save(commit=False)
    reply.investor = parent_comm.investor
    reply.sender = request.user
    reply.parent = parent_comm
    if not reply.subject.startswith("RE:"):
        reply.subject = f"RE: {parent_comm.subject}"
    reply.save()
    messages.success(request, "Respuesta enviada.")
    return redirect(inbox_url)


@staff_required
def control_view(request):
    """Comprobaciones automaticas del fondo (solo lectura)."""
    checks = control_service.run_checks()
    return render(request, "investors/control.html", {
        "checks": checks,
        "totals": control_service.summary(checks),
    })


@staff_required
def investor_tax_view(request, pk):
    """Informacion fiscal anual del inversor (orientativa, FIFO). Imprimible / PDF."""
    investor = get_object_or_404(Investor.objects.select_related("user"), pk=pk)
    today = timezone.localdate()
    year_raw = request.GET.get("year", "")
    year = int(year_raw) if year_raw.isdigit() and 2000 <= int(year_raw) <= today.year else today.year
    report = tax_service.build_tax_report(investor, year)
    return render(request, "investors/investor_tax.html", {
        "investor": investor,
        "report": report,
        "year_closed": year < today.year,
    })


@staff_required
@require_POST
def transaction_reverse(request, pk):
    """Anula un movimiento registrando el contrario (no se borra nada)."""
    tx = get_object_or_404(InvestorFundTransaction.objects.select_related("investor"), pk=pk)
    try:
        reversals = reversals_service.reverse_transaction(tx, user=request.user, reason=request.POST.get("reason", ""))
    except ValidationError as exc:
        messages.error(request, f"No se pudo anular: {exc.messages[0]}")
    else:
        extra = " y su comisión de entrada" if len(reversals) > 1 else ""
        messages.success(request, f"Movimiento #{tx.pk}{extra} anulado. Registra una valoración nueva si el patrimonio ha cambiado.")
    return redirect("investors:investor_detail", pk=tx.investor_id)
