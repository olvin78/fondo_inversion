"""
Datos para la pantalla de nueva operacion de cartera (compra/venta de activos
por el fondo). La plantilla solo muestra y previsualiza; la validacion real
esta en FundTradeForm.
"""
from django.db.models import OuterRef, Subquery
from django.urls import reverse

from applications.funds.models import Fund, FundPosition, FundTrade
from applications.products.models import Product
from core.utils.decimal import round4


def _products_data():
    last_trade = FundTrade.objects.filter(product=OuterRef("pk")).order_by("-created_at")
    qs = (
        Product.objects.filter(is_active=True)
        .select_related("currency", "asset_class")
        .annotate(last_price=Subquery(last_trade.values("price")[:1]))
        .order_by("name")
    )
    return [
        {
            "id": p.id,
            "name": p.name,
            "ticker": p.ticker or "",
            "isin": p.isin or "",
            "asset_class": p.asset_class.name,
            "currency": p.currency.code,
            "symbol": p.currency.symbol or p.currency.code,
            "last_price": float(round4(p.last_price)) if p.last_price else None,
        }
        for p in qs
    ]


def _positions_data():
    """{fund_id: {product_id: {qty, avg}}} con las posiciones abiertas."""
    data = {}
    for pos in FundPosition.objects.filter(quantity__gt=0):
        data.setdefault(str(pos.fund_id), {})[str(pos.product_id)] = {
            "qty": float(round4(pos.quantity)),
            "avg": float(round4(pos.avg_price)),
        }
    return data


def _recent_trades(limit=5):
    return FundTrade.objects.select_related("fund", "product__currency").order_by("-created_at")[:limit]


def trade_context(form, product=None) -> dict:
    """Contexto de la plantilla. `form` aporta los valores a restaurar si hubo errores."""
    def value(name):
        raw = form[name].value()
        return str(raw) if raw not in (None, "") else ""

    return {
        "form": form,
        "product": product,
        "funds_data": [{"id": f.id, "name": f.name, "currency": f.currency} for f in Fund.objects.order_by("name")],
        "products_data": _products_data(),
        "positions_data": _positions_data(),
        "recent_trades": _recent_trades(),
        "trade_config": {
            "fund": value("fund"),
            "product": value("product") or (str(product.id) if product else ""),
            "type": value("transaction_type") or "BUY",
            "quantity": value("quantity"),
            "price": value("price"),
            "createProductUrl": f'{reverse("products:create")}?next={reverse("funds:transaction_create")}',
        },
    }
