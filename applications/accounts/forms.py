from django import forms
from django.contrib.auth import get_user_model
from allauth.account.forms import ChangePasswordForm

from applications.investors.models import Investor


User = get_user_model()

INPUT = {"class": "fcp-input"}


class ClientChangePasswordForm(ChangePasswordForm):
    """Los clientes cambian su contraseña sin introducir la anterior."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not (self.user.is_staff or self.user.is_superuser):
            self.fields.pop("oldpassword", None)


class SignupRequestForm(forms.Form):
    email = forms.EmailField(
        label="Correo electrónico",
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
    )



class UserProfileForm(forms.ModelForm):
    """
    Nombre y apellidos. El email NO se edita aqui: lo gestiona allauth
    (/accounts/email/), que exige verificar la nueva direccion.
    """

    class Meta:
        model = User
        fields = ["first_name", "last_name"]
        widgets = {
            "first_name": forms.TextInput(attrs=INPUT),
            "last_name": forms.TextInput(attrs=INPUT),
        }


class InvestorProfileForm(forms.ModelForm):
    # Datos que solo puede modificar el gestor. Al estar deshabilitados,
    # Django ignora lo que llegue en el POST para estos campos.
    MANAGER_ONLY_FIELDS = ("document_id", "risk_level", "address", "city", "postal_code", "country")

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user", None)
        super().__init__(*args, **kwargs)
        if user and not user.is_staff:
            for name in self.MANAGER_ONLY_FIELDS:
                self.fields[name].disabled = True

    class Meta:
        model = Investor
        fields = [
            "document_id",
            "phone",
            "birth_date",
            "address",
            "city",
            "postal_code",
            "country",
            "risk_level",
        ]
        widgets = {
            "document_id": forms.TextInput(attrs=INPUT),
            "phone": forms.TextInput(attrs={**INPUT, "type": "tel"}),
            "birth_date": forms.DateInput(attrs={**INPUT, "type": "date"}, format="%Y-%m-%d"),
            "address": forms.TextInput(attrs=INPUT),
            "city": forms.TextInput(attrs=INPUT),
            "postal_code": forms.TextInput(attrs=INPUT),
            "country": forms.TextInput(attrs=INPUT),
            "risk_level": forms.Select(attrs=INPUT),
        }
