from allauth.account.signals import user_signed_up
from django.dispatch import receiver

from .models import Investor


@receiver(user_signed_up, dispatch_uid="investors.assign_client_code_on_signup")
def assign_client_code_on_signup(sender, user, **kwargs):
    """Asigna una ficha sin fondos ni participaciones al registrarse."""
    Investor.objects.get_or_create(user=user)
