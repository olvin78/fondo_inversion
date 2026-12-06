"""
Bandeja de comunicaciones del gestor.

Cada comunicacion raiz (sin parent) es un hilo; sus respuestas cuelgan de
`replies`. Un hilo esta "pendiente" cuando el ultimo mensaje lo escribio el
inversor (nadie del equipo gestor le ha contestado todavia).
"""
from dataclasses import dataclass
from datetime import date

from django.db.models import Prefetch, Q
from django.utils import timezone

from applications.investors.models import Communication

STATUS_CHOICES = [("", "Todos"), ("pending", "Pendientes"), ("answered", "Respondidos"), ("sent", "Enviados")]


@dataclass
class Thread:
    root: Communication
    messages: list

    @property
    def last(self) -> Communication:
        return self.messages[-1]

    @property
    def pending(self) -> bool:
        """El inversor espera respuesta."""
        return not self.last.sender.is_staff

    @property
    def started_by_investor(self) -> bool:
        return not self.root.sender.is_staff

    @property
    def status(self) -> str:
        if self.pending:
            return "pending"
        return "answered" if self.started_by_investor else "sent"

    @property
    def reply_count(self) -> int:
        return len(self.messages) - 1


def _search(qs, q):
    return qs.filter(
        Q(identifier__icontains=q)
        | Q(subject__icontains=q)
        | Q(message__icontains=q)
        | Q(investor__user__username__icontains=q)
        | Q(investor__user__first_name__icontains=q)
        | Q(investor__user__last_name__icontains=q)
        | Q(investor__client_code__icontains=q)
        | Q(replies__message__icontains=q)
    ).distinct()


def build_threads(q: str = "", category: str = "") -> list:
    replies = Communication.objects.select_related("sender").order_by("created_at")
    qs = (
        Communication.objects.filter(parent__isnull=True)
        .select_related("sender", "investor__user")
        .prefetch_related(Prefetch("replies", queryset=replies))
    )
    if q:
        qs = _search(qs, q)
    valid_categories = {value for value, _ in Communication.CATEGORY_CHOICES}
    if category in valid_categories:
        qs = qs.filter(category=category)

    threads = [Thread(root=c, messages=[c, *c.replies.all()]) for c in qs]
    threads.sort(key=lambda t: t.last.created_at, reverse=True)
    return threads


def summarize(threads: list, today: date) -> dict:
    month_start = today.replace(day=1)
    return {
        "total": len(threads),
        "pending": sum(1 for t in threads if t.status == "pending"),
        "answered": sum(1 for t in threads if t.status == "answered"),
        "sent": sum(1 for t in threads if t.status == "sent"),
        "this_month": sum(
            1 for t in threads for m in t.messages if timezone.localtime(m.created_at).date() >= month_start
        ),
    }
