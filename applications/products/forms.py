import re

from django import forms

from .models import Product

ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}\d$")


def isin_error(isin: str):
    """Valida el formato y el digito de control de un ISIN. Devuelve el error o None."""
    if not ISIN_RE.match(isin):
        return "El ISIN tiene 12 caracteres: 2 letras de país, 9 letras o números y 1 dígito de control (ej.: US0378331005)."
    # Digito de control: letras -> numeros (A=10..Z=35) y algoritmo de Luhn.
    digits = "".join(str(int(c, 36)) for c in isin[:-1])
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 0:
            n *= 2
            n = n - 9 if n > 9 else n
        total += n
    if (10 - total % 10) % 10 != int(isin[-1]):
        return "El dígito de control del ISIN no es correcto. Revisa que esté bien copiado."
    return None


class ProductForm(forms.ModelForm):
    # Admite el ISIN pegado con espacios o guiones: se limpia en clean_isin (12 caracteres).
    isin = forms.CharField(
        label="Código ISIN", required=False, max_length=20,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: US0378331005", "autocomplete": "off", "class": "uppercase tabular"}),
    )

    class Meta:
        model = Product
        fields = [
            "name", "ticker", "isin", "asset_class", "currency",
            "country", "sector", "industry", "strategy",
            "description", "is_active", "show_in_map",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Ej.: Apple Inc.", "autocomplete": "off"}),
            "ticker": forms.TextInput(attrs={"placeholder": "Ej.: AAPL", "autocomplete": "off", "class": "uppercase"}),
            "description": forms.Textarea(attrs={"rows": 4, "class": "min-h-[120px]", "placeholder": "Qué es, por qué está en cartera, notas para el equipo…"}),
        }
        labels = {
            "name": "Nombre del activo",
            "ticker": "Símbolo (ticker)",
            "isin": "Código ISIN",
            "asset_class": "Clase de activo",
            "currency": "Moneda de cotización",
            "country": "País",
            "sector": "Sector",
            "industry": "Industria",
            "strategy": "Estrategia",
            "description": "Descripción",
            "is_active": "Habilitado para operar",
            "show_in_map": "Mostrar en el mapa de activos",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                continue
            css = widget.attrs.get("class", "")
            widget.attrs["class"] = f"field {css}".strip()
            if isinstance(field, forms.ModelChoiceField):
                field.empty_label = "— Sin especificar —" if not field.required else "— Elige una opción —"
            if self.errors.get(name):
                widget.attrs["class"] += " is-invalid"
        self.fields["name"].widget.attrs["autofocus"] = True

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean_ticker(self):
        ticker = (self.cleaned_data.get("ticker") or "").strip().upper()
        return ticker or None

    def clean_isin(self):
        isin = re.sub(r"[\s-]", "", self.cleaned_data.get("isin") or "").upper()
        if not isin:
            return None
        error = isin_error(isin)
        if error:
            raise forms.ValidationError(error)
        duplicate = Product.objects.filter(isin=isin).exclude(pk=self.instance.pk).first()
        if duplicate:
            raise forms.ValidationError(f"Ya existe un activo con este ISIN: {duplicate.name}.")
        return isin

    def clean(self):
        data = super().clean()
        sector, industry = data.get("sector"), data.get("industry")
        if industry:
            if sector is None:
                data["sector"] = industry.sector  # la industria determina el sector
            elif industry.sector_id != sector.pk:
                self.add_error("industry", f"{industry.name} pertenece al sector {industry.sector.name}, no a {sector.name}.")
        ticker, currency = data.get("ticker"), data.get("currency")
        if ticker and currency:
            duplicate = (Product.objects.filter(ticker__iexact=ticker, currency=currency)
                         .exclude(pk=self.instance.pk).first())
            if duplicate:
                self.add_error("ticker", f"Ya existe {duplicate.name} con el ticker {ticker} en {currency.code}.")
        return data
