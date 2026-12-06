from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.contrib.auth.forms import UserCreationForm
from django.contrib import messages
from django.core.exceptions import MultipleObjectsReturned
from django.urls import reverse
from django.views.decorators.cache import never_cache

from allauth.account.models import EmailAddress
from allauth.socialaccount.adapter import get_adapter as get_social_adapter
from allauth.socialaccount.models import SocialApp
from allauth.socialaccount.providers.google.views import oauth2_login as allauth_google_login

from .forms import UserProfileForm, InvestorProfileForm


def _google_oauth_app(request):
    try:
        app = get_social_adapter(request).get_app(request, provider="google")
    except (SocialApp.DoesNotExist, MultipleObjectsReturned):
        return None
    return app if app.client_id.strip() and app.secret.strip() else None


def google_login(request):
    if not _google_oauth_app(request):
        messages.info(request, "El acceso con Google no está disponible. Puedes entrar con tu correo y contraseña.")
        return redirect("account_login")
    if request.GET.get("process") == "connect" and not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), login_url=reverse("account_login"))
    return allauth_google_login(request)


# Registro manual SI QUIERES uno adicional aparte de allauth
def register(request):
    if request.method == "POST":
        form = UserCreationForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect("account_login")  # login de allauth
    else:
        form = UserCreationForm()
    return render(request, "accounts/register.html", {"form": form})


# Dashboard personalizado
@login_required
def dashboard_view(request):
    return render(request, "accounts/dashboard.html")


@login_required
@never_cache
def signup_complete(request):
    investor = getattr(request.user, "investor_profile", None)
    if not investor or not investor.client_code:
        return redirect("investors:dashboard")
    return render(request, "account/signup_complete.html", {"investor_code": investor.client_code})


@login_required
def profile_view(request):
    user = request.user
    investor = getattr(user, "investor_profile", None)

    if request.method == "POST":
        user_form = UserProfileForm(request.POST, instance=user)
        investor_form = InvestorProfileForm(request.POST, instance=investor, user=user) if investor else None

        if user_form.is_valid() and (investor_form is None or investor_form.is_valid()):
            user_form.save()
            if investor_form is not None:
                investor_form.save()
            messages.success(request, "Perfil actualizado correctamente.")
            return redirect("accounts:profile")
    else:
        user_form = UserProfileForm(instance=user)
        investor_form = InvestorProfileForm(instance=investor, user=user) if investor else None

    in_panel = user.is_staff
    return render(
        request,
        "accounts/profile.html",
        {
            "user_form": user_form,
            "investor_form": investor_form,
            "investor": investor,
            "in_panel": in_panel,
            "base_template": "gestor/layout.html" if in_panel else "base.html",
            "completeness": _profile_completeness(user, investor),
            "primary_email": _primary_email(user),
            "google_available": bool(_google_oauth_app(request)),
            "google_connected": user.socialaccount_set.filter(provider="google").exists(),
        },
    )


PROFILE_FIELDS = {
    "document_id": "DNI / Pasaporte",
    "phone": "Teléfono",
    "birth_date": "Fecha de nacimiento",
    "address": "Dirección",
    "city": "Ciudad",
    "postal_code": "Código postal",
    "country": "País",
}


def _profile_completeness(user, investor) -> dict:
    """Porcentaje de datos del perfil rellenados y lista de los que faltan."""
    checks = {"Nombre": user.first_name, "Apellidos": user.last_name}
    if investor:
        checks.update({label: getattr(investor, field) for field, label in PROFILE_FIELDS.items()})
    done = sum(1 for v in checks.values() if v)
    return {
        "percent": round(done / len(checks) * 100),
        "missing": [k for k, v in checks.items() if not v],
    }


def _primary_email(user):
    """Email principal y si esta verificado (allauth)."""
    address = EmailAddress.objects.filter(user=user, primary=True).first()
    return {"email": address.email if address else user.email, "verified": bool(address and address.verified)}
