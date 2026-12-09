"""
Datos del mapa de activos: posiciones geolocalizadas de la cartera y
elementos estrategicos (nodos). Se entregan como JSON a la plantilla.
"""
from collections import defaultdict
from decimal import Decimal

from applications.funds.models import FundPosition
from applications.home.models import MapElement
from applications.home.services.country_geo import COUNTRY_CENTROIDS
from core.utils.decimal import round4

ZERO = Decimal("0.0000")


def build_map_data(fund=None) -> dict:
    qs = FundPosition.objects.filter(quantity__gt=0).select_related(
        "product__country", "product__asset_class", "product__currency"
    )
    if fund is not None:
        qs = qs.filter(fund=fund)

    # Una entrada por activo (sumando fondos)
    by_product = {}
    for pos in qs:
        p = pos.product
        entry = by_product.setdefault(p.id, {
            "id": p.id,
            "name": p.name,
            "ticker": p.ticker or "",
            "country": p.country.name if p.country_id else "",
            "country_iso": p.country.iso_code if p.country_id else "",
            "asset_class": p.asset_class.name if p.asset_class_id else "",
            "currency": (p.currency.symbol or p.currency.code) if p.currency_id else "",
            "quantity": ZERO,
            "cost": ZERO,
            "lat": p.location.y if p.location else None,
            "lng": p.location.x if p.location else None,
        })
        entry["quantity"] += pos.quantity
        entry["cost"] += pos.quantity * pos.avg_price

    total = sum((e["cost"] for e in by_product.values()), ZERO)
    positions = []
    for e in by_product.values():
        e["weight"] = float(round4(e["cost"] / total * 100)) if total else 0.0
        e["quantity"] = float(round4(e["quantity"]))
        e["cost"] = float(round4(e["cost"]))
        positions.append(e)
    positions.sort(key=lambda e: e["cost"], reverse=True)

    countries = defaultdict(lambda: {"weight": 0.0, "count": 0, "iso": "", "assets": []})
    for e in positions:
        key = e["country"] or "Sin país"
        countries[key]["weight"] += e["weight"]
        countries[key]["count"] += 1
        countries[key]["iso"] = e["country_iso"]
        countries[key]["assets"].append({
            "name": e["name"],
            "ticker": e["ticker"],
            "weight": e["weight"],
        })
    by_country = sorted(
        ({"name": k, "weight": round(v["weight"], 2), "count": v["count"]} for k, v in countries.items()),
        key=lambda c: c["weight"],
        reverse=True,
    )

    # Puntos por pais para pintar la exposicion geografica en el mapa.
    country_points = []
    for name, agg in countries.items():
        centroid = COUNTRY_CENTROIDS.get(agg["iso"])
        if not centroid:
            continue
        country_points.append({
            "iso": agg["iso"],
            "name": name,
            "weight": round(agg["weight"], 2),
            "count": agg["count"],
            "assets": sorted(agg["assets"], key=lambda a: a["weight"], reverse=True),
            "lat": centroid[0],
            "lng": centroid[1],
        })
    country_points.sort(key=lambda c: c["weight"], reverse=True)

    elements = [
        {
            "name": el.name,
            "type": el.element_type.name if el.element_type_id else "",
            "country": el.country.name if el.country_id else "",
            "icon": el.element_type.icon.url if el.element_type_id and el.element_type.icon else "",
            "lat": el.location.y,
            "lng": el.location.x,
        }
        for el in MapElement.objects.filter(is_active=True, show_in_map=True, location__isnull=False)
        .select_related("element_type", "country")
    ]

    located = [e for e in positions if e["lat"] is not None]
    with_country = sum(1 for e in positions if e["country_iso"])
    return {
        "positions": positions,
        "countries": country_points,
        "elements": elements,
        "by_country": by_country,
        "stats": {
            "positions": len(positions),
            "located": len(located),
            "unlocated": len(positions) - len(located),
            "with_country": with_country,
            "coverage": round(with_country / len(positions) * 100) if positions else 0,
            "countries": len([c for c in by_country if c["name"] != "Sin país"]),
            "elements": len(elements),
        },
        "top_country": next((c for c in by_country if c["name"] != "Sin país"), None),
    }
