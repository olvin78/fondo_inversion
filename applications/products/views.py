import json
import re

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.shortcuts import render, get_object_or_404, redirect
from django.http import JsonResponse
from django.http import HttpResponse
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from .models import Product, Sector, Industry, Strategy, AssetClass, Currency, Country, Region
from .forms import ProductForm
from .services.catalog import build_catalog
from django.views.generic import TemplateView
from applications.funds.models import Fund
from django.contrib.admin.views.decorators import staff_member_required

@staff_member_required
def product_list(request):
    rows, allocation, stats, top = build_catalog()
    return render(request, "products/product_list.html", {
        "rows": rows, "allocation": allocation, "stats": stats, "top": top,
    })


@staff_member_required
def catalog_pdf(request):
    from .services.catalog_pdf import build_catalog_pdf, catalog_pdf_filename

    response = HttpResponse(build_catalog_pdf(), content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="{catalog_pdf_filename()}"'
    )
    return response

def _safe_next(request):
    """URL interna a la que volver tras guardar (p. ej. la pantalla de operaciones)."""
    nxt = request.POST.get("next") or request.GET.get("next") or ""
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return nxt
    return ""


def _form_context(form, *, product=None, next_url=""):
    """Datos para el formulario: catalogos para la creacion rapida y comprobaciones en vivo."""
    others = Product.objects.exclude(pk=product.pk) if product else Product.objects.all()
    return {
        "form": form,
        "edit_mode": product is not None,
        "product": product,
        "next_url": next_url,
        "regions": Region.objects.order_by("name"),
        "sectors": Sector.objects.order_by("name"),
        "product_form_data": {
            "industrySector": {str(i.pk): i.sector_id for i in Industry.objects.only("id", "sector_id")},
            "countries": {c.iso_code: c.pk for c in Country.objects.only("id", "iso_code")},
            "isins": {p.isin: p.name for p in others.exclude(isin__isnull=True).exclude(isin="").only("isin", "name")},
            "quickAddUrl": reverse("products:quick_add"),
        },
    }


def _after_save(request, product, next_url, created):
    verb = "registrado" if created else "actualizado"
    messages.success(request, f"Activo {product.name} {verb} correctamente.")
    if next_url:
        sep = "&" if "?" in next_url else "?"
        return redirect(f"{next_url}{sep}product={product.pk}")
    return redirect("products:detail", pk=product.pk)


@staff_member_required
def product_create(request):
    next_url = _safe_next(request)
    form = ProductForm(request.POST or None)
    if request.method == "POST":
        if form.is_valid():
            return _after_save(request, form.save(), next_url, created=True)
        messages.error(request, "Revisa los campos marcados.")
    return render(request, "products/product_form.html", _form_context(form, next_url=next_url))


@staff_member_required
def product_detail(request, pk):
    product = get_object_or_404(Product, pk=pk)
    return render(request, "products/product_detail.html", {"product": product})

@staff_member_required
def product_edit(request, pk):
    product = get_object_or_404(Product, pk=pk)
    next_url = _safe_next(request)
    form = ProductForm(request.POST or None, instance=product)
    if request.method == "POST":
        if form.is_valid():
            return _after_save(request, form.save(), next_url, created=False)
        messages.error(request, "Revisa los campos marcados.")
    return render(request, "products/product_form.html", _form_context(form, product=product, next_url=next_url))


def _clean_code(value, max_len):
    return re.sub(r"\s+", "", value or "").upper()[:max_len]


@staff_member_required
@require_POST
def product_quick_add(request):
    """Alta rapida de un elemento de catalogo desde el formulario de activo (JSON)."""
    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"success": False, "error": "Datos no válidos."}, status=400)

    type_ = data.get("type")
    name = " ".join(str(data.get("name") or "").split())
    if not name:
        return JsonResponse({"success": False, "error": "Indica el nombre."}, status=400)

    try:
        with transaction.atomic():
            if type_ == "currency":
                code = _clean_code(data.get("code"), 10)
                if not code:
                    return JsonResponse({"success": False, "error": "Indica el código ISO (ej.: JPY)."}, status=400)
                obj = Currency.objects.create(code=code, name=name, symbol=str(data.get("symbol") or "")[:5])
            elif type_ == "country":
                code = _clean_code(data.get("iso_code"), 2)
                if len(code) != 2 or not code.isalpha():
                    return JsonResponse({"success": False, "error": "El código de país son 2 letras (ej.: JP)."}, status=400)
                region = Region.objects.filter(pk=data.get("region_id")).first() if str(data.get("region_id") or "").isdigit() else None
                obj = Country.objects.create(iso_code=code, name=name, region=region, currency=_clean_code(data.get("currency"), 10))
            elif type_ in ("asset_class", "sector", "strategy", "industry"):
                model = {"asset_class": AssetClass, "sector": Sector, "strategy": Strategy, "industry": Industry}[type_]
                code = _clean_code(data.get("code"), model._meta.get_field("code").max_length)
                if not code:
                    return JsonResponse({"success": False, "error": "Indica el código."}, status=400)
                extra = {}
                if type_ == "industry":
                    sector = Sector.objects.filter(pk=data.get("sector_id")).first() if str(data.get("sector_id") or "").isdigit() else None
                    if sector is None:
                        return JsonResponse({"success": False, "error": "Elige el sector de la industria."}, status=400)
                    extra["sector"] = sector
                obj = model.objects.create(code=code, name=name, **extra)
            else:
                return JsonResponse({"success": False, "error": "Tipo no válido."}, status=400)
    except IntegrityError:
        return JsonResponse({"success": False, "error": "Ya existe un elemento con ese código."}, status=400)

    payload = {"success": True, "id": obj.pk, "name": str(obj)}
    if type_ == "industry":
        payload["sector_id"] = obj.sector_id
    if type_ == "country":
        payload["iso_code"] = obj.iso_code
    return JsonResponse(payload)


@staff_member_required
def product_delete(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if request.method == "POST":
        try:
            product.delete()
        except ProtectedError:
            messages.error(request, f"{product.name} tiene operaciones o posiciones en cartera y no se puede borrar. Deshabilítalo para que no aparezca al operar.")
            return redirect("products:detail", pk=pk)
        messages.success(request, f"Activo {product.name} eliminado.")
        return redirect("products:list")
    return redirect("products:detail", pk=pk)

class FundMapView(TemplateView):
    template_name = ("home/map.html")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # context['products'] = Product.objects.all()
        return context
