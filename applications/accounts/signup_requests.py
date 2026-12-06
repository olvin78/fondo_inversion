import secrets

from allauth.account.models import EmailAddress
from allauth.utils import build_absolute_uri
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from applications.investors.models import Investor

from .models import SignupRequest

TOKEN_SALT = "fondocapital.activate-approved-account"
TOKEN_MAX_AGE = 48 * 60 * 60


def account_exists(email):
    user_model = get_user_model()
    return (
        user_model.objects.filter(email__iexact=email).exists()
        or user_model.objects.filter(username__iexact=email).exists()
        or EmailAddress.objects.filter(email__iexact=email).exists()
    )


def submit_request(email):
    email = email.strip().lower()
    if not account_exists(email):
        SignupRequest.objects.get_or_create(email=email)


@transaction.atomic
def review_request(pk, reviewer, approve):
    signup = SignupRequest.objects.select_for_update().get(pk=pk)
    if signup.status != SignupRequest.Status.PENDING:
        raise ValidationError("La solicitud ya fue revisada.")
    if approve and account_exists(signup.email):
        raise ValidationError("Ya existe una cuenta con ese correo.")
    signup.status = SignupRequest.Status.APPROVED if approve else SignupRequest.Status.REJECTED
    signup.reviewed_at = timezone.now()
    signup.reviewed_by = reviewer
    signup.save(update_fields=["status", "reviewed_at", "reviewed_by"])
    return signup


def send_activation(request, signup):
    if signup.status != SignupRequest.Status.APPROVED or account_exists(signup.email):
        raise ValidationError("Solo se pueden enviar enlaces para solicitudes aprobadas sin activar.")
    token = signing.dumps(signup.pk, salt=TOKEN_SALT)
    url = build_absolute_uri(request, reverse("accounts:signup_activate", args=[token]))
    body = render_to_string("account/email/approved_signup.txt", {"activation_url": url})
    send_mail("FondoCapital · Activa tu cuenta", body, None, [signup.email])


def get_activation(token):
    try:
        pk = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE)
    except signing.BadSignature:
        return None
    if not isinstance(pk, int):
        return None
    return SignupRequest.objects.filter(pk=pk, status=SignupRequest.Status.APPROVED).first()


@transaction.atomic
def activate(pk, password):
    signup = SignupRequest.objects.select_for_update().get(pk=pk)
    if signup.status != SignupRequest.Status.APPROVED or account_exists(signup.email):
        raise ValidationError("El enlace ya no está disponible.")
    user = get_user_model().objects.create_user(
        username=f"fc_{secrets.token_hex(12)}", email=signup.email, password=password,
    )
    EmailAddress.objects.create(user=user, email=signup.email, verified=True, primary=True)
    Investor.objects.create(user=user)
    signup.status = SignupRequest.Status.ACTIVATED
    signup.activated_at = timezone.now()
    signup.save(update_fields=["status", "activated_at"])
