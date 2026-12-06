from django import forms
from decimal import Decimal
from django.db import transaction

from .models import Fund, FundPosition, FundTrade
from applications.products.models import Product

class FundTradeForm(forms.ModelForm):
    """
    Compra o venta de un activo por el fondo. Valida aqui lo que el modelo
    no comprueba antes de guardar (importes positivos y venta <= posicion).
    """

    class Meta:
        model = FundTrade
        fields = ["fund", "product", "transaction_type", "quantity", "price"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(is_active=True)

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        if quantity <= 0:
            raise forms.ValidationError("La cantidad debe ser mayor que cero.")
        return quantity

    def clean_price(self):
        price = self.cleaned_data["price"]
        if price <= 0:
            raise forms.ValidationError("El precio debe ser mayor que cero.")
        return price

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("transaction_type") == "SELL" and cleaned.get("fund") and cleaned.get("product") and cleaned.get("quantity"):
            position = FundPosition.objects.filter(fund=cleaned["fund"], product=cleaned["product"]).first()
            held = position.quantity if position else 0
            if cleaned["quantity"] > held:
                self.add_error("quantity", f"El fondo solo tiene {held:.4f} unidades de este activo.")
        return cleaned

    def save(self, commit=True):
        # FundTrade.save() actualiza la posicion; si falla, no debe quedar la operacion guardada.
        with transaction.atomic():
            return super().save(commit=commit)


class FundForm(forms.ModelForm):
    class Meta:
        model = Fund
        fields = [
            "name",
            "description",
            "manager",
            "currency",
            "nav_actual",
            "risk_level",
            "is_open",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 4}),
            "manager": forms.TextInput(attrs={"class": "form-control"}),
            "currency": forms.Select(attrs={"class": "form-select"}),
            "nav_actual": forms.NumberInput(attrs={"class": "form-control", "step": "0.0001"}),
            "risk_level": forms.Select(attrs={"class": "form-select"}),
            "is_open": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }


# =========================
# COMISIONES DEL FONDO
# =========================

# Limites orientativos de la normativa espanola para IIC (Real Decreto 1082/2012):
# suscripcion/reembolso hasta 5 %, gestion sobre patrimonio hasta 2,25 % anual.
MAX_ENTRY_FEE_PERCENT = Decimal("5")
MAX_MANAGEMENT_FEE_PERCENT = Decimal("2.25")


def fee_recipient_queryset():
    """Usuarios que pueden cobrar comisiones: gestores y usuarios con ficha de inversor."""
    from django.contrib.auth import get_user_model
    from django.db.models import Q

    return (
        get_user_model().objects.filter(is_active=True)
        .filter(Q(is_staff=True) | Q(investor_profile__isnull=False))
        .distinct().order_by("first_name", "last_name", "username")
    )


class RecipientChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, user):
        name = user.get_full_name() or user.username
        return f"{name} ({user.email})" if user.email else name


class FundFeesForm(forms.Form):
    """Configuracion de comisiones de un fondo. Los porcentajes se introducen en % (1 = 1 %)."""

    entry_percent = forms.DecimalField(
        label="Comisión de suscripción (%)", min_value=Decimal("0"), max_value=MAX_ENTRY_FEE_PERCENT,
        max_digits=6, decimal_places=2,
        widget=forms.NumberInput(attrs={"step": "0.01", "class": "field tabular", "inputmode": "decimal"}),
    )
    management_percent = forms.DecimalField(
        label="Comisión de gestión anual (%)", min_value=Decimal("0"), max_value=MAX_MANAGEMENT_FEE_PERCENT,
        max_digits=6, decimal_places=2,
        widget=forms.NumberInput(attrs={"step": "0.01", "class": "field tabular", "inputmode": "decimal"}),
    )
    management_start = forms.DateField(
        label="Devengar desde", required=False,
        widget=forms.DateInput(attrs={"type": "date", "class": "field"}),
    )
    recipient = RecipientChoiceField(
        label="Destinatario de las comisiones", queryset=fee_recipient_queryset(),
        empty_label="— Elige un usuario —",
        widget=forms.Select(attrs={"class": "field"}),
    )

    def __init__(self, *args, fund=None, **kwargs):
        self.fund = fund
        if fund is not None and "initial" not in kwargs and not args:
            from applications.funds.services import fees

            kwargs["initial"] = {
                "entry_percent": (fund.entry_fee_rate * 100).quantize(Decimal("0.01")),
                "management_percent": (fund.management_fee_rate * 100).quantize(Decimal("0.01")),
                "management_start": fund.management_fee_start,
                "recipient": fees.fee_recipient_user(fund),
            }
        super().__init__(*args, **kwargs)
        self.fields["recipient"].queryset = fee_recipient_queryset()

    def clean(self):
        data = super().clean()
        if data.get("management_percent") and not data.get("management_start"):
            # Sin fecha, la comision empieza a devengarse hoy (nunca con efecto retroactivo).
            from django.utils import timezone
            data["management_start"] = timezone.localdate()
        return data

    def save(self):
        fund, data = self.fund, self.cleaned_data
        fund.entry_fee_rate = (data["entry_percent"] / 100).quantize(Decimal("0.0001"))
        fund.management_fee_rate = (data["management_percent"] / 100).quantize(Decimal("0.0001"))
        fund.management_fee_start = data["management_start"]
        fund.fee_recipient = data["recipient"]
        fund.save(update_fields=["entry_fee_rate", "management_fee_rate", "management_fee_start", "fee_recipient", "updated_at"])
        return fund


class FeeCollectForm(forms.Form):
    """Cobro de la comision de gestion pendiente."""

    amount = forms.DecimalField(
        label="Importe a cobrar (€)", min_value=Decimal("0.01"), max_digits=20, decimal_places=2,
        widget=forms.NumberInput(attrs={"step": "0.01", "class": "field tabular", "inputmode": "decimal"}),
    )
    method = forms.ChoiceField(
        label="Forma de cobro",
        choices=[("UNITS", "En participaciones"), ("CASH", "En dinero")],
        initial="UNITS", widget=forms.RadioSelect,
    )
    note = forms.CharField(
        label="Nota", required=False, max_length=255,
        widget=forms.TextInput(attrs={"class": "field", "placeholder": "Opcional"}),
    )
