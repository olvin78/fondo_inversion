from types import SimpleNamespace

from allauth.account.models import EmailAddress
from allauth.core.exceptions import ImmediateHttpResponse
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core import mail, signing
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from applications.investors.models import Investor

from .adapters import ApprovalSocialAccountAdapter
from .models import SignupRequest
from .signup_requests import TOKEN_SALT


@override_settings(
    ACCOUNT_SIGNUP_APPROVER="gestor-aprobaciones",
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    ACCOUNT_RATE_LIMITS=False,
)
class SignupRequestTests(TestCase):
    email = "solicitud@example.test"
    password = "Una-clave-de-prueba!456"

    def setUp(self):
        self.users = get_user_model()
        self.approver = self.users.objects.create_superuser("gestor-aprobaciones", "gestor@example.test", self.password)
        self.admin_url = reverse("admin:accounts_signuprequest_changelist")

    def submit(self):
        response = self.client.post(reverse("account_signup"), {"email": self.email})
        self.assertRedirects(response, reverse("accounts:signup_requested"))
        return SignupRequest.objects.get(email=self.email)

    def review(self, signup, action):
        return self.client.post(self.admin_url, {"action": action, "_selected_action": [signup.pk]})

    def test_request_does_not_create_account_and_is_idempotent(self):
        signup = self.submit()
        self.assertEqual(self.submit().pk, signup.pk)
        self.assertFalse(self.users.objects.filter(email=self.email).exists())
        self.assertFalse(Investor.objects.filter(user__email=self.email).exists())
        self.assertEqual(len(mail.outbox), 0)
        self.client.post(reverse("account_login"), {"login": self.email, "password": self.password})
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_only_designated_manager_can_approve(self):
        signup = self.submit()
        another_admin = self.users.objects.create_superuser("otro-gestor", "otro@example.test", self.password)
        self.client.force_login(another_admin)
        self.assertEqual(self.review(signup, "approve").status_code, 403)
        signup.refresh_from_db()
        self.assertEqual(signup.status, SignupRequest.Status.PENDING)

    def test_activation_requires_approval_and_email_link(self):
        signup = self.submit()
        token = signing.dumps(signup.pk, salt=TOKEN_SALT)
        activation = reverse("accounts:signup_activate", args=[token])
        self.assertEqual(self.client.get(activation).status_code, 400)
        self.client.force_login(self.approver)
        mail.outbox.clear()  # el aviso de login de gestor no forma parte de la prueba
        self.assertEqual(self.review(signup, "approve").status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, SignupRequest.Status.APPROVED)
        self.assertEqual(signup.reviewed_by, self.approver)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("/accounts/signup/activate/", mail.outbox[0].body)
        self.assertEqual(mail.outbox[0].to, [self.email])
        self.assertFalse(self.users.objects.filter(email=self.email).exists())
        self.client.logout()
        self.assertEqual(self.client.get(activation).status_code, 200)
        self.assertFalse(self.users.objects.filter(email=self.email).exists())
        form_data = {"new_password1": self.password, "new_password2": self.password}
        self.assertEqual(self.client.post(activation, form_data).status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, SignupRequest.Status.ACTIVATED)
        user = self.users.objects.get(email=self.email)
        self.assertTrue(user.check_password(self.password))
        self.assertTrue(EmailAddress.objects.filter(user=user, email=self.email, verified=True).exists())
        self.assertTrue(user.investor_profile.client_code.startswith("INV-"))
        self.assertFalse(user.investor_profile.fund_positions.exists())
        self.assertEqual(self.client.post(activation, form_data).status_code, 400)
        self.assertEqual(self.users.objects.filter(email=self.email).count(), 1)
        response = self.client.post(reverse("account_login"), {
            "login": self.email, "password": self.password, "next": reverse("accounts:signup_complete"),
        }, follow=True)
        self.assertContains(response, user.investor_profile.client_code)

    def test_rejected_request_cannot_be_activated(self):
        signup = self.submit()
        self.client.force_login(self.approver)
        mail.outbox.clear()  # el aviso de login de gestor no forma parte de la prueba
        self.assertEqual(self.review(signup, "reject").status_code, 302)
        self.client.logout()
        token = signing.dumps(signup.pk, salt=TOKEN_SALT)
        self.assertEqual(self.client.get(reverse("accounts:signup_activate", args=[token])).status_code, 400)
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(self.users.objects.filter(email=self.email).exists())

    def test_unknown_google_user_is_redirected_without_creating_account(self):
        request = RequestFactory().get("/accounts/google/login/callback/")
        request.user = AnonymousUser()
        adapter = ApprovalSocialAccountAdapter(request)
        sociallogin = SimpleNamespace(is_existing=False, state={"process": "login"})
        with self.assertRaises(ImmediateHttpResponse) as raised:
            adapter.pre_social_login(request, sociallogin)
        self.assertEqual(raised.exception.response["Location"], reverse("account_signup"))
        self.assertFalse(adapter.is_open_for_signup(request, sociallogin))
        sociallogin.is_existing = True
        self.assertIsNone(adapter.pre_social_login(request, sociallogin))


@override_settings(
    ACCOUNT_RATE_LIMITS=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class PasswordChangeTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            "cliente-password", "cliente-password@example.test", "ContraseñaAnterior!123"
        )
        self.url = reverse("account_change_password")

    def test_requires_login(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_client_changes_password_without_current_password(self):
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "fc-login-card")
        self.assertContains(response, "Cambiar contraseña")
        self.assertNotContains(response, 'name="oldpassword"')
        response = self.client.post(self.url, {
            "password1": "UnaNuevaContraseña!456",
            "password2": "UnaNuevaContraseña!456",
        })
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("UnaNuevaContraseña!456"))

    def test_mismatch_and_weak_password_are_rejected(self):
        self.client.force_login(self.user)
        for password1, password2 in [("UnaNuevaContraseña!456", "Otra!456"), ("123", "123")]:
            response = self.client.post(self.url, {"password1": password1, "password2": password2})
            self.assertEqual(response.status_code, 200)
            self.user.refresh_from_db()
            self.assertTrue(self.user.check_password("ContraseñaAnterior!123"))

    def test_staff_still_requires_current_password(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertContains(response, 'name="oldpassword"')

    def test_account_screens_use_fondo_capital_layout(self):
        response = self.client.get(reverse("account_reset_password"))
        self.assertContains(response, "fc-login-card")
        self.client.force_login(self.user)
        for name in ("account_email", "account_logout"):
            with self.subTest(name=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "fc-login-card")
                self.assertNotContains(response, "<strong>Menu:</strong>")
