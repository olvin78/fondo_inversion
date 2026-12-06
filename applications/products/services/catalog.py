"""
Catalogo de activos con su posicion en cartera, para la pagina de Activos.
"""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from applications.funds.models import FundPosition
from applications.products.models import Product
from core.utils.decimal import round4

ZERO = Decimal("0.0000")


@dataclass
class ProductRow:
    product: Product
    quantity: Decimal
    cost: Decimal
    weight: Decimal
    trades: int

    @property
    def in_portfolio(self) -> bool:
        return self.quantity > 0


def build_catalog():
    from django.db.models import Count

    products = (
        Product.objects.select_related("asset_class", "sector", "strategy", "currency", "country__region")
        .annotate(n_trades=Count("fund_trades"))
        .order_by("name")
    )
    holdings = defaultdict(lambda: {"quantity": ZERO, "cost": ZERO})
    for pos in FundPosition.objects.filter(quantity__gt=0):
        h = holdings[pos.product_id]
        h["quantity"] += pos.quantity
        h["cost"] += pos.quantity * pos.avg_price

    total_cost = sum((h["cost"] for h in holdings.values()), ZERO)
    rows = []
    for p in products:
        h = holdings.get(p.id, {"quantity": ZERO, "cost": ZERO})
        rows.append(ProductRow(
            product=p,
            quantity=round4(h["quantity"]),
            cost=round4(h["cost"]),
            weight=round4(h["cost"] / total_cost * 100) if total_cost else ZERO,
            trades=p.n_trades,
        ))
    rows.sort(key=lambda r: (r.cost, r.product.name), reverse=True)

    by_class = defaultdict(lambda: {"count": 0, "cost": ZERO})
    for r in rows:
        key = r.product.asset_class.name if r.product.asset_class_id else "Sin clase"
        by_class[key]["count"] += 1
        by_class[key]["cost"] += r.cost
    allocation = sorted(
        ({"label": k, "count": v["count"], "cost": float(round4(v["cost"]))} for k, v in by_class.items()),
        key=lambda x: (x["cost"], x["count"]),
        reverse=True,
    )

    stats = {
        "total": len(rows),
        "in_portfolio": sum(1 for r in rows if r.in_portfolio),
        "asset_classes": len(by_class),
        "countries": len({r.product.country_id for r in rows if r.product.country_id}),
        "portfolio_cost": round4(total_cost),
    }
    top = [
        {"label": r.product.ticker or r.product.name, "weight": float(r.weight)}
        for r in rows if r.in_portfolio
    ][:10]
    return rows, allocation, stats, top
