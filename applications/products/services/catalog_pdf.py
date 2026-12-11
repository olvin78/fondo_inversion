"""PDF del catalogo de activos para la pagina de Activos."""
from django.template.loader import render_to_string
from django.utils import timezone

from .catalog import build_catalog


def catalog_pdf_filename():
    return f"FondoCapital-Activos-{timezone.localdate():%Y%m%d}.pdf"


def build_catalog_pdf():
    rows, allocation, stats, top = build_catalog()
    total = float(stats["portfolio_cost"] or 0)
    for item in allocation:
        item["pct"] = round(item["cost"] / total * 100, 2) if total else 0
    has_sector = any(row.product.sector_id for row in rows)
    html = render_to_string(
        "products/catalog_pdf.html",
        {
            "rows": rows,
            "allocation": allocation,
            "stats": stats,
            "top": top,
            "has_sector": has_sector,
            "generated_at": timezone.localtime(),
        },
    )
    from weasyprint import HTML

    return HTML(string=html).write_pdf()
