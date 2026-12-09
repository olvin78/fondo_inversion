"""PDF de la invitación: la misma carta A4 que se ve en la vista previa."""
import logging
import re
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.template.loader import render_to_string

logger = logging.getLogger(__name__)

STATIC_SRC = re.compile(r'src="(/static/[^"]+)"')


def pdf_filename(invitation) -> str:
    reference = invitation.reference or f"INVIT-{invitation.pk:06d}"
    return f"Invitacion-FondoCapital-{reference}.pdf"


def _local_static_urls(html):
    """WeasyPrint no debe pedir los estáticos por HTTP al propio servidor."""

    def replace(match):
        relative = match.group(1)[len("/static/"):]
        path = finders.find(relative)
        return f'src="{Path(path).as_uri()}"' if path else match.group(0)

    return STATIC_SRC.sub(replace, html)


def build_invitation_pdf(invitation, *, context, regulation_pages):
    """Devuelve el PDF de la carta y, si existe, del reglamento NOR-01."""
    from weasyprint import HTML

    pages = [{"url": Path(path).as_uri()} for path in regulation_pages]
    html = render_to_string(
        "investors/invitation_pdf.html",
        {
            **context,
            "invitation_page_count": 2 + len(pages),
            "regulation_pages": pages,
        },
    )
    return HTML(
        string=_local_static_urls(html), base_url=str(settings.BASE_DIR),
    ).write_pdf()
