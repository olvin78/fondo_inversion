"""
Plantillas rapidas para comunicaciones del gestor a un inversor.

Se rellenan en el servidor con los datos del inversor; el gestor siempre puede
editar el texto antes de enviarlo. No incluyen informacion de comisiones (privada).
"""
from django.utils import formats, timezone

TEMPLATES = [
    {
        "key": "report",
        "label": "Informe de posición",
        "category": "REPORT",
        "subject": "Tu posición en {fondo} a {fecha}",
        "body": (
            "Hola {nombre}:\n\n"
            "Te resumimos tu posición en {fondo} a fecha {fecha}:\n\n"
            "· Participaciones: {participaciones}\n"
            "· Valor de la participación: {nav} €\n"
            "· Valor de tu posición: {valor} €\n\n"
            "Recuerda que puedes consultar el detalle y tus movimientos en tu panel en cualquier momento.\n\n"
            "Un saludo,\n{gestor}"
        ),
    },
    {
        "key": "welcome",
        "label": "Bienvenida",
        "category": "INFO",
        "subject": "Bienvenido a {fondo}",
        "body": (
            "Hola {nombre}:\n\n"
            "Te damos la bienvenida a {fondo}. Desde tu panel podrás ver en todo momento tus participaciones, "
            "su valor y tus movimientos.\n\n"
            "Si tienes cualquier duda, responde a este mensaje y te contestaremos lo antes posible.\n\n"
            "Un saludo,\n{gestor}"
        ),
    },
    {
        "key": "docs",
        "label": "Pedir documentación",
        "category": "ACTION",
        "subject": "Necesitamos completar tus datos",
        "body": (
            "Hola {nombre}:\n\n"
            "Para tener tu ficha completa necesitamos que nos facilites los siguientes datos:\n\n"
            "{faltan}\n\n"
            "Puedes responder a este mensaje adjuntando la documentación.\n\n"
            "Gracias,\n{gestor}"
        ),
    },
    {
        "key": "tax",
        "label": "Información fiscal",
        "category": "TAX",
        "subject": "Información fiscal del ejercicio {ano_anterior}",
        "body": (
            "Hola {nombre}:\n\n"
            "Te adjuntamos el resumen fiscal de tu inversión en {fondo} correspondiente al ejercicio {ano_anterior}, "
            "con las ganancias o pérdidas de los reembolsos y tu posición a cierre de año.\n\n"
            "Te recomendamos revisarlo con tu asesor antes de presentar la declaración.\n\n"
            "Un saludo,\n{gestor}"
        ),
    },
    {
        "key": "meeting",
        "label": "Proponer reunión",
        "category": "MEETING",
        "subject": "¿Hablamos sobre tu inversión?",
        "body": (
            "Hola {nombre}:\n\n"
            "Me gustaría comentar contigo la evolución de {fondo} y resolver cualquier duda que tengas. "
            "¿Qué día y hora te vienen bien esta semana o la próxima?\n\n"
            "Un saludo,\n{gestor}"
        ),
    },
]


def _num(value, decimals):
    return formats.number_format(value, decimals, use_l10n=True, force_grouping=True)


def render_templates(investor, investor_file, sender) -> list:
    """Devuelve las plantillas con los datos del inversor ya sustituidos."""
    today = timezone.localdate()
    main = investor_file.active_positions[0] if investor_file.active_positions else None
    data = {
        "nombre": investor.user.first_name or investor.user.username,
        "fondo": main.fund.name if main else "el fondo",
        "fecha": today.strftime("%d/%m/%Y"),
        "participaciones": _num(main.total_participations, 4) if main else "0",
        "nav": _num(main.nav, 4) if main else "—",
        "valor": _num(investor_file.value, 2),
        "faltan": "\n".join(f"· {f}" for f in investor_file.missing_fields) or "· (revisa tu ficha)",
        "ano_anterior": today.year - 1,
        "gestor": sender.get_full_name() or sender.username,
    }
    return [{**t, "subject": t["subject"].format(**data), "body": t["body"].format(**data)} for t in TEMPLATES]
