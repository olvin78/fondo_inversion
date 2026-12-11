from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class ProductAccessTests(TestCase):
    """Las pantallas de activos son solo para gestores y deben mandar al login web."""

    def test_anonymous_is_redirected_to_web_login(self):
        response = self.client.get(reverse("products:list"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/accounts/login/"))

    def test_client_is_redirected_to_web_login(self):
        user = get_user_model().objects.create_user(
            "cliente-activos", "cliente-activos@example.test", "clave-segura-123"
        )
        self.client.force_login(user)
        response = self.client.get(reverse("products:list"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/accounts/login/"))
