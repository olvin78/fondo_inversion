import re

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Communication, Investor, Invitation

User = get_user_model()

ATTACHMENT_EXTENSIONS = {"pdf", "jpg", "jpeg", "png", "docx", "xlsx"}
ATTACHMENT_MAX_MB = 10


class InvitationForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["purpose"].initial = "PARTICIPATE"
        funds = self.fields["fund"].queryset
        if funds.count() == 1:
            self.fields["fund"].initial = funds.first().pk

    class Meta:
        model = Invitation
        fields = ["first_name", "email", "purpose", "fund", "notes"]
        widgets = {
            "first_name": forms.TextInput(attrs={"class": "field", "placeholder": "Ej.: Lucía", "autocomplete": "given-name"}),
            "email": forms.EmailInput(attrs={"class": "field", "placeholder": "nombre@ejemplo.com", "autocomplete": "email"}),
            "purpose": forms.Select(attrs={"class": "field"}),
            "fund": forms.Select(attrs={"class": "field"}),
            "notes": forms.Textarea(attrs={"class": "field !h-auto", "rows": 3, "placeholder": "Contexto privado para preparar la invitación"}),
        }

    def clean_first_name(self):
        name = " ".join(self.cleaned_data["first_name"].split())
        if not name:
            raise forms.ValidationError("Indica el nombre.")
        return name

    def clean(self):
        data = super().clean()
        if data.get("purpose") in {"PARTICIPATE", "COLLABORATE"} and not data.get("fund"):
            self.add_error("fund", "Selecciona el fondo para esta invitación.")
        return data


class CommunicationForm(forms.ModelForm):
    """Comunicacion formal (nueva o respuesta). Valida el adjunto: tipo y tamano."""

    class Meta:
        model = Communication
        fields = ["subject", "category", "message", "attachment"]
        widgets = {
            "subject": forms.TextInput(attrs={"class": "field", "placeholder": "Ej.: Informe trimestral del fondo", "maxlength": 255}),
            "category": forms.Select(attrs={"class": "field"}),
            "message": forms.Textarea(attrs={"class": "field !h-auto min-h-[260px] leading-relaxed", "rows": 12,
                                             "placeholder": "Escribe el comunicado…"}),
            "attachment": forms.FileInput(attrs={"accept": ",".join(f".{x}" for x in sorted(ATTACHMENT_EXTENSIONS))}),
        }

    def clean_subject(self):
        return " ".join(self.cleaned_data["subject"].split())

    def clean_message(self):
        message = self.cleaned_data["message"].strip()
        if not message:
            raise forms.ValidationError("Escribe el mensaje.")
        return message

    def clean_attachment(self):
        f = self.cleaned_data.get("attachment")
        if not f:
            return f
        ext = f.name.rsplit(".", 1)[-1].lower() if "." in f.name else ""
        if ext not in ATTACHMENT_EXTENSIONS:
            raise forms.ValidationError("Formato no permitido. Usa PDF, JPG, PNG, DOCX o XLSX.")
        if f.size > ATTACHMENT_MAX_MB * 1024 * 1024:
            raise forms.ValidationError(f"El archivo supera {ATTACHMENT_MAX_MB} MB.")
        return f


DNI_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"
DNI_RE = re.compile(r"^\d{8}[A-Z]$")
NIE_RE = re.compile(r"^[XYZ]\d{7}[A-Z]$")
PASSPORT_RE = re.compile(r"^[A-Z0-9]{5,20}$")
PHONE_RE = re.compile(r"^\+?[\d\s().-]{9,20}$")
MIN_INVESTOR_AGE = 18


def normalize_document_id(value: str) -> str:
    return re.sub(r"[\s.-]", "", value or "").upper()


def document_id_error(doc: str):
    """Valida DNI/NIE (letra de control) o pasaporte. Devuelve el error o None."""
    if DNI_RE.match(doc) or NIE_RE.match(doc):
        digits = doc[:-1].replace("X", "0").replace("Y", "1").replace("Z", "2")
        if DNI_LETTERS[int(digits) % 23] != doc[-1]:
            return "La letra del DNI/NIE no es correcta."
        return None
    if not PASSPORT_RE.match(doc):
        return "Formato no válido: usa un DNI, NIE o número de pasaporte."
    return None


def _adult_birth_limit():
    """Ultima fecha de nacimiento posible para alguien con la edad minima hoy."""
    today = timezone.localdate()
    try:
        return today.replace(year=today.year - MIN_INVESTOR_AGE)
    except ValueError:  # 29 de febrero
        return today.replace(year=today.year - MIN_INVESTOR_AGE, day=28)


class InvestorCreateForm(forms.ModelForm):
    """
    Alta de inversor por el gestor: crea el usuario de acceso y su ficha
    de inversor en una sola transaccion.
    """

    first_name = forms.CharField(label="Nombre", max_length=150)
    last_name = forms.CharField(label="Apellidos", max_length=150)
    email = forms.EmailField(label="Email")
    password = forms.CharField(label="Contraseña inicial", strip=False, widget=forms.PasswordInput(render_value=True))

    class Meta:
        model = Investor
        fields = ["document_id", "phone", "birth_date", "risk_level", "address", "city", "postal_code", "country"]
        widgets = {"birth_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}


    PLACEHOLDERS = {
        "email": "nombre@correo.com",
        "document_id": "12345678Z",
        "phone": "+34 600 000 000",
        "address": "Calle, número, piso",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            field.widget.attrs.setdefault("class", "field")
            if name in self.PLACEHOLDERS:
                field.widget.attrs["placeholder"] = self.PLACEHOLDERS[name]
        # Evita que el navegador rellene con las credenciales del propio gestor.
        self.fields["email"].widget.attrs["autocomplete"] = "off"
        self.fields["password"].widget.attrs["autocomplete"] = "new-password"
        self.fields["birth_date"].widget.attrs["max"] = _adult_birth_limit().isoformat()
        if self.errors:
            for name in self.errors:
                if name in self.fields:
                    self.fields[name].widget.attrs["class"] += " is-invalid"

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).exists():
            raise forms.ValidationError("Ya existe un usuario con este email.")
        return email

    def clean_document_id(self):
        doc = normalize_document_id(self.cleaned_data.get("document_id"))
        if not doc:
            return None
        error = document_id_error(doc)
        if error:
            raise forms.ValidationError(error)
        if Investor.objects.filter(document_id__iexact=doc).exists():
            raise forms.ValidationError("Ya existe un inversor con este documento.")
        return doc

    def clean_phone(self):
        phone = (self.cleaned_data.get("phone") or "").strip()
        if phone and (not PHONE_RE.match(phone) or len(re.sub(r"\D", "", phone)) < 9):
            raise forms.ValidationError("Introduce un teléfono válido (mínimo 9 dígitos).")
        return phone or None

    def clean_birth_date(self):
        birth = self.cleaned_data.get("birth_date")
        if not birth:
            return None
        today = timezone.localdate()
        if birth > today:
            raise forms.ValidationError("La fecha de nacimiento no puede ser futura.")
        age = today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day))
        if age < MIN_INVESTOR_AGE:
            raise forms.ValidationError(f"El inversor debe tener al menos {MIN_INVESTOR_AGE} años.")
        if age > 120:
            raise forms.ValidationError("Revisa la fecha de nacimiento.")
        return birth

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get("password")
        if password and cleaned.get("email"):
            candidate = User(
                username=cleaned["email"], email=cleaned["email"],
                first_name=cleaned.get("first_name", ""), last_name=cleaned.get("last_name", ""),
            )
            try:
                validate_password(password, candidate)
            except forms.ValidationError as exc:
                self.add_error("password", exc)
        return cleaned

    @transaction.atomic
    def save(self, commit=True):
        data = self.cleaned_data
        user = User.objects.create_user(
            username=data["email"], email=data["email"], password=data["password"],
            first_name=data["first_name"].strip(), last_name=data["last_name"].strip(),
        )
        investor = super().save(commit=False)
        investor.user = user
        investor.save()
        return investor
