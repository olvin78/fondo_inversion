from django.http import JsonResponse, HttpResponse
from django.shortcuts import render, get_object_or_404, redirect
from django.views.generic import TemplateView
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib import messages
from django.utils import timezone
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from .models import FundTrade
from .forms import FeeCollectForm, FundFeesForm, FundTradeForm, FundForm
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from django.db import transaction as db_transaction
from core.utils.decimal import round4
from applications.funds.models import Fund, ValorDiarioFondo
from applications.investors.models import Investor
from applications.funds.services import factsheet, fees, overview
from applications.funds.services.trading import trade_context
from applications.products.models import Product


@staff_member_required
def fund_list(request):
    cards = overview.fund_cards(request.user, timezone.localdate())
    totals = {
        "capital": round4(sum((c.capital_total for c in cards), Decimal("0"))),
        "investors": sum(c.active_investors for c in cards),
        "open": sum(1 for c in cards if c.fund.is_open),
        "outdated": sum(1 for c in cards if c.valuation_outdated),
    }
    return render(request, "funds/fund_list.html", {"cards": cards, "totals": totals})


@staff_member_required
def fund_create(request):
    if request.method == "POST":
        form = FundForm(request.POST)
        if form.is_valid():
            fund = form.save(commit=False)
            fund.created_by = request.user
            fund.save()
            messages.success(request, "Fondo creado correctamente.")
            return redirect("funds:create")
    else:
        form = FundForm()

    return render(request, "funds/fund_create.html", {"form": form})


@staff_member_required
def fund_detail(request, pk):
    """Ficha del fondo con metricas reales (funds/services/factsheet.py)."""
    fund = get_object_or_404(Fund, pk=pk)
    fs = factsheet.build_factsheet(fund)
    range_key = request.GET.get("range", "all")
    return render(request, "funds/fund_detail.html", {
        "fund": fund,
        "fs": fs,
        "range_key": range_key if range_key in {"today", "7d", "15d", "30d", "3m", "6m", "1y", "all"} else "all",
        "funds": Fund.objects.order_by("id"),
        "month_names": factsheet.MONTHS,
    })


@staff_member_required
def fund_sheet_pdf(request, pk):
    """Ficha del fondo en PDF, con formato de informe bancario."""
    from applications.funds.services import fund_sheet

    fund = get_object_or_404(Fund, pk=pk)
    response = HttpResponse(
        fund_sheet.build_fund_sheet_pdf(fund),
        content_type="application/pdf",
    )
    response["Content-Disposition"] = (
        f'attachment; filename="{fund_sheet.sheet_filename(fund)}"'
    )
    return response


@staff_member_required
def fund_evolution_data(request, pk):
    fund = get_object_or_404(Fund, pk=pk)
    range_key = request.GET.get("range", "30d")
    start_param = request.GET.get("start")
    end_param = request.GET.get("end")
    today = timezone.now().date()

    start_date = None
    end_date = None

    if start_param or end_param:
        try:
            if start_param:
                start_date = timezone.datetime.fromisoformat(start_param).date()
            if end_param:
                end_date = timezone.datetime.fromisoformat(end_param).date()
        except ValueError:
            start_date = None
            end_date = None

    if not start_date or not end_date:
        if range_key == "today":
            start_date = today
            end_date = today
        elif range_key == "7d":
            start_date = today - timezone.timedelta(days=6)
            end_date = today
        elif range_key == "15d":
            start_date = today - timezone.timedelta(days=14)
            end_date = today
        elif range_key == "6m":
            start_date = today - timezone.timedelta(days=183)
            end_date = today
        elif range_key == "1y":
            start_date = today - timezone.timedelta(days=365)
            end_date = today
        else:
            start_date = today - timezone.timedelta(days=30)
            end_date = today

    if start_date > end_date:
        start_date, end_date = end_date, start_date

    valores_diarios = (
        fund.valores_diarios
        .filter(fecha__gte=start_date, fecha__lte=end_date)
        .order_by("fecha")
    )

    labels = [v.fecha.strftime("%d/%m") for v in valores_diarios]
    data = [float(round4(v.nav)) for v in valores_diarios]

    return JsonResponse({
        "labels": labels,
        "data": data,
    })


@staff_member_required
def transaction_list(request):
    filters = overview.parse_trade_filters(request.GET)
    qs = overview.trades_queryset(filters)
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "funds/fundTrade_list.html", {
        "filters": filters,
        "summary": overview.summarize_trades(qs),
        "page": page,
        "positions": overview.current_positions(filters.fund),
        "funds": Fund.objects.order_by("name"),
        "type_choices": overview.TRADE_TYPES,
        "querystring": query.urlencode(),
    })


@staff_member_required
def transaction_detail(request, pk):
    transaction = get_object_or_404(FundTrade, pk=pk)
    return render(request, "funds/fundTrade_detail.html", {"transaction": transaction})


@staff_member_required
def transaction_create(request):
    product = None
    product_id = request.GET.get("product")
    if product_id and product_id.isdigit():
        product = get_object_or_404(Product, id=product_id)

    if request.method == "POST":
        form = FundTradeForm(request.POST)
        if form.is_valid():
            try:
                trade = form.save()
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                action = "Compra" if trade.transaction_type == "BUY" else "Venta"
                messages.success(
                    request,
                    f"{action} de {trade.quantity.normalize():f} {trade.product.ticker or trade.product.name} registrada en {trade.fund.name}.",
                )
                return redirect("funds:transaction_list")
    else:
        form = FundTradeForm(initial={"product": product} if product else None)

    return render(request, "funds/fundTrade_form.html", trade_context(form, product))


@staff_member_required
def crear_valor_diario(request):
    if request.method != "POST":
        return redirect("investors:dashboard-gestor")

    fund_id = request.POST.get("fund_id")
    fecha_str = request.POST.get("fecha")
    capital_ibkr_raw = request.POST.get("capital_ibkr", "0")
    capital_binance_raw = request.POST.get("capital_binance", "0")

    fund = get_object_or_404(Fund, pk=fund_id)

    try:
        capital_ibkr = Decimal(capital_ibkr_raw or "0")
        capital_binance = Decimal(capital_binance_raw or "0")
    except InvalidOperation:
        messages.error(request, "Valores de capital no válidos.")
        return redirect("investors:dashboard-gestor")

    fecha = timezone.now().date()
    if fecha_str:
        try:
            fecha = timezone.datetime.fromisoformat(fecha_str).date()
        except ValueError:
            messages.error(request, "Fecha no válida.")
            return redirect("investors:dashboard-gestor")

    if fecha > timezone.localdate():
        messages.error(request, "No se puede registrar una valoración con fecha futura.")
        return redirect("investors:dashboard-gestor")
    if not (capital_ibkr.is_finite() and capital_binance.is_finite()) or capital_ibkr < 0 or capital_binance < 0:
        messages.error(request, "El capital de los brókers no puede ser negativo.")
        return redirect("investors:dashboard-gestor")

    with db_transaction.atomic():
        valor, _ = ValorDiarioFondo.objects.update_or_create(
            fund=fund,
            fecha=fecha,
            defaults={
                "capital_interactive_broker": capital_ibkr,
                "capital_binance": capital_binance,
                "creado_por": request.user,
            }
        )
        # Si se corrige una fecha pasada, las posteriores recalculan su comision.
        fees.recompute_from(fund, fecha + timedelta(days=1))

    detail = f" Valor de la participación: {valor.nav:.4f} €."
    if valor.comision_devengada:
        detail += f" Comisión de gestión devengada: {valor.comision_devengada:.2f} €."
    messages.success(request, "Valoración registrada." + detail)
    return redirect("investors:dashboard-gestor")


@staff_member_required
def fund_fees(request, pk=None):
    """Comisiones del fondo: configuracion, comision de gestion pendiente, cobros e historial."""
    funds = list(Fund.objects.order_by("id"))
    if not funds:
        messages.info(request, "Crea un fondo antes de configurar sus comisiones.")
        return redirect("funds:create")
    fund = get_object_or_404(Fund, pk=pk) if pk else funds[0]
    url = redirect("funds:fees", pk=fund.pk)

    config_form = FundFeesForm(fund=fund)
    collect_form = FeeCollectForm()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "config":
            config_form = FundFeesForm(request.POST, fund=fund)
            if config_form.is_valid():
                config_form.save()
                messages.success(request, "Comisiones del fondo actualizadas.")
                return url
            messages.error(request, "Revisa los datos de las comisiones.")
        elif action == "collect":
            collect_form = FeeCollectForm(request.POST)
            if collect_form.is_valid():
                data = collect_form.cleaned_data
                try:
                    payment = fees.collect_management_fee(
                        fund=fund, amount=data["amount"], method=data["method"],
                        user=request.user, note=data["note"],
                    )
                except ValidationError as exc:
                    messages.error(request, exc.messages[0])
                    return url
                how = (f"en {payment.transaction.participations:.4f} participaciones"
                       if payment.transaction else "en dinero (retíralo del bróker)")
                messages.success(request, f"Cobro de {payment.amount:.2f} € registrado {how}.")
                return url
            messages.error(request, "Revisa el importe a cobrar.")
        else:
            return url

    summary = fees.fee_summary(fund)
    if not collect_form.is_bound and summary.pending > 0:
        collect_form = FeeCollectForm(initial={"amount": summary.pending.quantize(Decimal("0.01"), rounding="ROUND_DOWN"), "method": "UNITS"})

    context = {
        "fund": fund,
        "funds": funds,
        "summary": summary,
        "config_form": config_form,
        "collect_form": collect_form,
        "payments": fund.fee_payments.select_related("recipient", "transaction", "created_by")[:50],
        "accruals": fund.valores_diarios.filter(comision_devengada__gt=0).order_by("-fecha")[:30],
        "entry_fees": fees.entry_fee_transactions(fund).select_related("investor__user").order_by("-created_at")[:30],
    }
    return render(request, "funds/fund_fees.html", context)
