from decimal import Decimal
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from applications.funds.models import Fund, ValorDiarioFondo
from applications.investors.models import (
    ClientRequest,
    Communication,
    Invitation,
    InvitationSend,
    Investor,
    InvestorFund,
    InvestorFundTransaction,
)
from applications.investors.services.participations import buy_participations


class ClientRequestFlowTests(TestCase):
    """Solicitudes de aportacion/reembolso: estados, ejecucion y permisos."""

    def setUp(self):
        User = get_user_model()
        self.manager = User.objects.create_user(
            "gestor-solicitudes", "gestor-solicitudes@example.test", "clave-segura-123",
            first_name="Gestor", is_staff=True,
        )
        self.other_staff = User.objects.create_user(
            "otro-gestor", "otro-gestor@example.test", "clave-segura-123", is_staff=True,
        )
        self.client_user = User.objects.create_user(
            "inversor-solicitudes", "inversor-solicitudes@example.test", "clave-segura-123",
            first_name="Ana", last_name="Prueba",
        )
        self.investor = Investor.objects.create(user=self.client_user)

        self.fund = Fund.objects.create(
            name="Fondo de prueba", currency="EUR", is_open=True,
            entry_fee_rate=Decimal("0.0000"), fee_recipient=self.manager,
        )
        self._set_nav(Decimal("10.0000"))

    def _set_nav(self, nav):
        today = timezone.localdate()
        valor, _ = ValorDiarioFondo.objects.update_or_create(
            fund=self.fund, fecha=today,
            defaults={
                "capital_interactive_broker": Decimal("1000.0000"),
                "capital_binance": Decimal("0.0000"),
            },
        )
        ValorDiarioFondo.objects.filter(pk=valor.pk).update(nav=nav)
        self.fund.nav_actual = nav
        self.fund.save(update_fields=["nav_actual"])

    def _create_request(self, kind, **target):
        self.client.force_login(self.client_user)
        data = {"kind": kind, "fund": self.fund.pk, "note": "Prueba"}
        data.update(target)
        response = self.client.post(reverse("investors:client_request_create"), data)
        self.assertEqual(response.status_code, 302)
        return ClientRequest.objects.latest("id")

    def _approve(self, req, user=None):
        self.client.force_login(user or self.manager)
        return self.client.post(reverse("investors:client_request_approve", args=[req.pk]))

    def _execute(self, req, user=None):
        self.client.force_login(user or self.manager)
        return self.client.post(reverse("investors:client_request_execute", args=[req.pk]))

    def test_contribution_flow_creates_real_transaction(self):
        req = self._create_request("CONTRIBUTION", amount="100")
        self.assertEqual(req.status, ClientRequest.Status.PENDING)
        self.assertEqual(req.amount, Decimal("100.0000"))

        self._approve(req)
        req.refresh_from_db()
        self.assertEqual(req.status, ClientRequest.Status.APPROVED)
        self.assertEqual(req.reviewed_by, self.manager)

        self._execute(req)
        req.refresh_from_db()
        self.assertEqual(req.status, ClientRequest.Status.EXECUTED)
        self.assertIsNotNone(req.transaction)
        self.assertEqual(req.transaction.transaction_type, "BUY")
        self.assertEqual(req.transaction.nav_price, Decimal("10.0000"))
        self.assertEqual(req.transaction.participations, Decimal("10.0000"))

        position = InvestorFund.objects.get(investor=self.investor, fund=self.fund)
        self.assertEqual(position.participations, Decimal("10.0000"))
        self.assertTrue(Communication.objects.filter(
            investor=self.investor, subject__contains=req.reference,
        ).exists())

    def test_withdrawal_flow_reduces_position(self):
        buy_participations(
            investor=self.investor, fund=self.fund, amount=Decimal("100"),
            nav_price=Decimal("10.0000"), executed_by="test", created_by=self.manager,
        )
        req = self._create_request("WITHDRAWAL", participations="4")
        self._approve(req)
        self._execute(req)
        req.refresh_from_db()

        self.assertEqual(req.status, ClientRequest.Status.EXECUTED)
        self.assertEqual(req.transaction.transaction_type, "SELL")
        self.assertEqual(req.transaction.participations, Decimal("4.0000"))
        position = InvestorFund.objects.get(investor=self.investor, fund=self.fund)
        self.assertEqual(position.participations, Decimal("6.0000"))

    def test_withdrawal_cannot_exceed_position(self):
        self.client.force_login(self.client_user)
        response = self.client.post(reverse("investors:client_request_create"), {
            "kind": "WITHDRAWAL", "fund": self.fund.pk, "participations": "1",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(ClientRequest.objects.exists())

    def test_reject_requires_reason_and_notifies(self):
        req = self._create_request("CONTRIBUTION", amount="50")
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("investors:client_request_reject", args=[req.pk]), {"staff_note": ""},
        )
        self.assertEqual(response.status_code, 302)
        req.refresh_from_db()
        self.assertEqual(req.status, ClientRequest.Status.PENDING)

        self.client.post(
            reverse("investors:client_request_reject", args=[req.pk]),
            {"staff_note": "Falta documentación"},
        )
        req.refresh_from_db()
        self.assertEqual(req.status, ClientRequest.Status.REJECTED)
        self.assertEqual(req.staff_note, "Falta documentación")
        self.assertTrue(Communication.objects.filter(
            investor=self.investor, message__contains="Falta documentación",
        ).exists())

    def test_client_cannot_see_or_act_on_other_clients_requests(self):
        req = self._create_request("CONTRIBUTION", amount="30")

        User = get_user_model()
        intruder = User.objects.create_user("intruso", "intruso@example.test", "clave-segura-123")
        Investor.objects.create(user=intruder)

        self.client.force_login(intruder)
        self.assertEqual(self.client.get(reverse("investors:client_request_detail", args=[req.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("investors:client_request_cancel", args=[req.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse("investors:client_request_execute", args=[req.pk])).status_code, 302)

        self.client.force_login(self.other_staff)
        self.assertEqual(self.client.get(reverse("investors:client_request_approve", args=[req.pk])).status_code, 405)

    def test_portal_pages_render(self):
        req = self._create_request("CONTRIBUTION", amount="100")

        self.client.force_login(self.client_user)
        for url in (
            reverse("investors:client_requests"),
            reverse("investors:client_requests") + "?status=PENDING",
            reverse("investors:client_request_create"),
            reverse("investors:client_request_create") + "?kind=WITHDRAWAL",
            reverse("investors:client_request_detail", args=[req.pk]),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

        self.client.force_login(self.manager)
        for url in (
            reverse("investors:client_requests"),
            reverse("investors:client_requests") + "?status=PENDING",
            reverse("investors:client_requests") + "?status=EXECUTED&q=ana",
            reverse("investors:client_requests") + "?q=sin-resultados",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(
            self.client.get(reverse("investors:client_request_detail", args=[req.pk])).status_code, 200
        )

        # El justificante tambien se renderiza con la operacion ya ejecutada.
        self._execute(req)
        self.client.force_login(self.client_user)
        self.assertEqual(
            self.client.get(reverse("investors:client_request_detail", args=[req.pk])).status_code, 200
        )

    def test_double_execution_is_rejected(self):
        req = self._create_request("CONTRIBUTION", amount="20")
        self._execute(req)
        req.refresh_from_db()
        self.assertEqual(req.status, ClientRequest.Status.EXECUTED)
        self._execute(req)
        req.refresh_from_db()
        self.assertEqual(ClientRequest.objects.filter(pk=req.pk, status="EXECUTED").count(), 1)
        self.assertEqual(InvestorFund.objects.get(investor=self.investor, fund=self.fund).participations, Decimal("2.0000"))


class MovementPDFTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.manager = User.objects.create_user("gestor-pdf", password="clave", is_staff=True)
        self.client_user = User.objects.create_user("cliente-pdf", password="clave")
        self.investor = Investor.objects.create(user=self.client_user)
        self.fund = Fund.objects.create(name="Fondo PDF", currency="EUR", is_open=True)
        self.url = reverse("investors:transaction_list_full")
        InvestorFundTransaction.objects.bulk_create([
            InvestorFundTransaction(
                investor=self.investor, fund=self.fund, transaction_type="BUY",
                participations=Decimal("1"), nav_price=Decimal("10"),
                amount=Decimal("10"), reference="PRUEBA-EXPORTACION",
            )
            for _ in range(30)
        ])

    def test_staff_pdf_contains_all_filtered_rows_not_only_page(self):
        from django.template.loader import render_to_string
        self.client.force_login(self.manager)
        with patch("applications.investors.services.movements_pdf.render_to_string", wraps=render_to_string) as render:
            response = self.client.get(self.url, {"export": "pdf", "q": "PRUEBA-EXPORTACION", "page": 2})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF-"))
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertEqual(response["Cache-Control"], "private, no-store")
        context = render.call_args.args[1]
        self.assertEqual(len(context["rows"]), 30)
        self.assertEqual(context["summary"].count, 30)
        self.assertEqual(context["filters"].q, "PRUEBA-EXPORTACION")
        self.assertEqual(context["average_amount"], Decimal("10"))
        self.assertEqual(context["ranking"][0]["total"], Decimal("300"))
        self.assertEqual(context["ranking"][0]["count"], 30)
        self.assertAlmostEqual(context["monthly"][0]["net"], 300)

    def test_empty_filter_still_generates_pdf(self):
        self.client.force_login(self.manager)
        response = self.client.get(self.url, {"export": "pdf", "q": "sin-coincidencias"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"%PDF-"))

    def test_export_is_not_available_to_clients(self):
        self.client.force_login(self.client_user)
        response = self.client.get(self.url, {"export": "pdf"})
        self.assertEqual(response.status_code, 302)
        self.assertNotEqual(response.get("Content-Type"), "application/pdf")

    def test_valuation_insights_respect_date_and_calculate_drawdown(self):
        from applications.investors.services.movements import MovementFilters, decorate
        from applications.investors.services.movements_pdf import valuation_insights

        today = timezone.localdate()
        ValorDiarioFondo.objects.bulk_create([
            ValorDiarioFondo(fund=self.fund, fecha=today - timedelta(days=3), participaciones=1, nav=Decimal("8")),
            ValorDiarioFondo(fund=self.fund, fecha=today - timedelta(days=2), participaciones=1, nav=Decimal("10")),
            ValorDiarioFondo(fund=self.fund, fecha=today - timedelta(days=1), participaciones=1, nav=Decimal("12")),
            ValorDiarioFondo(fund=self.fund, fecha=today, participaciones=1, nav=Decimal("9")),
        ])
        rows = decorate(InvestorFundTransaction.objects.select_related("investor__user", "fund"))
        filters = MovementFilters(date_from=today - timedelta(days=2))
        insight = valuation_insights(rows, filters, today)[0]
        self.assertEqual(insight["count"], 3)
        self.assertEqual(insight["change"], Decimal("-1"))
        self.assertEqual(insight["change_pct"], Decimal("-10"))
        self.assertEqual(insight["drawdown"], Decimal("25"))
        self.assertEqual(insight["minimum"].nav, Decimal("9"))
        self.assertEqual(insight["maximum"].nav, Decimal("12"))

    def test_single_valuation_does_not_invent_performance(self):
        from applications.investors.services.movements import MovementFilters, decorate
        from applications.investors.services.movements_pdf import valuation_insights

        today = timezone.localdate()
        ValorDiarioFondo.objects.bulk_create([
            ValorDiarioFondo(fund=self.fund, fecha=today, participaciones=1, nav=Decimal("10")),
        ])
        rows = decorate(InvestorFundTransaction.objects.select_related("investor__user", "fund"))
        insight = valuation_insights(rows, MovementFilters(), today)[0]
        self.assertEqual(insight["count"], 1)
        self.assertIsNone(insight["change_pct"])


class InvitationDeleteTests(TestCase):
    """Cualquier invitación se puede eliminar, siempre con confirmación."""

    def setUp(self):
        User = get_user_model()
        self.manager = User.objects.create_user(
            "gestor-invitaciones", "gestor-invitaciones@example.test", "clave-segura-123", is_staff=True,
        )
        self.investor_user = User.objects.create_user(
            "inversor-invitaciones", "inversor-invitaciones@example.test", "clave-segura-123",
        )
        self.invitation = Invitation.objects.create(
            first_name="Ana", purpose="MEETING", created_by=self.manager,
            saved_at=timezone.now(), sent_at=timezone.now(),
        )

    def test_get_only_shows_confirmation_and_does_not_delete(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("investors:invitation_delete", args=[self.invitation.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Invitation.objects.filter(pk=self.invitation.pk).exists())

    def test_staff_can_delete_an_already_sent_invitation(self):
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("investors:invitation_delete", args=[self.invitation.pk]), {"confirm": "yes"},
        )
        self.assertRedirects(response, reverse("investors:invitations"))
        self.assertFalse(Invitation.objects.filter(pk=self.invitation.pk).exists())

    def test_delete_without_confirmation_is_rejected(self):
        self.client.force_login(self.manager)
        response = self.client.post(reverse("investors:invitation_delete", args=[self.invitation.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Invitation.objects.filter(pk=self.invitation.pk).exists())

    def test_non_staff_cannot_delete(self):
        self.client.force_login(self.investor_user)
        response = self.client.post(
            reverse("investors:invitation_delete", args=[self.invitation.pk]), {"confirm": "yes"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Invitation.objects.filter(pk=self.invitation.pk).exists())


class InvitationResendTests(TestCase):
    """Una invitación ya enviada se puede volver a enviar a otro correo."""

    def setUp(self):
        User = get_user_model()
        self.manager = User.objects.create_user(
            "gestor-reenvio", "gestor-reenvio@example.test", "clave-segura-123", is_staff=True,
        )
        self.invitation = Invitation.objects.create(
            first_name="Ana", email="primero@example.test", purpose="MEETING",
            saved_at=timezone.now(), sent_at=timezone.now(), created_by=self.manager,
        )

    def test_preview_keeps_the_send_form_after_sent(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("investors:invitation_preview", args=[self.invitation.pk]))
        self.assertContains(response, "Enviar a otro correo")
        self.assertContains(response, 'value="primero@example.test"')

    @patch("applications.investors.views.send_email_brevo")
    def test_can_send_again_and_keeps_the_history(self, send_email):
        self.client.force_login(self.manager)
        url = reverse("investors:invitation_send", args=[self.invitation.pk])

        response = self.client.post(url, {"email": "segundo@example.test"})
        self.assertRedirects(response, reverse("investors:invitation_preview", args=[self.invitation.pk]))
        self.invitation.refresh_from_db()
        self.assertEqual(self.invitation.email, "segundo@example.test")
        self.assertEqual(send_email.call_args.kwargs["to"], ["segundo@example.test"])

        response = self.client.post(url, {"email": "tercero@example.test"})
        self.assertEqual(response.status_code, 302)
        self.invitation.refresh_from_db()
        self.assertEqual(self.invitation.email, "tercero@example.test")
        self.assertEqual(
            list(self.invitation.sends.order_by("id").values_list("email", flat=True)),
            ["segundo@example.test", "tercero@example.test"],
        )

    @patch("applications.investors.views.send_email_brevo")
    def test_invalid_email_is_rejected_without_sending(self, send_email):
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("investors:invitation_send", args=[self.invitation.pk]), {"email": "no-es-correo"},
        )
        self.assertRedirects(response, reverse("investors:invitation_preview", args=[self.invitation.pk]))
        send_email.assert_not_called()
        self.assertFalse(InvitationSend.objects.filter(invitation=self.invitation).exists())

    def test_pdf_download_returns_the_letter(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("investors:invitation_pdf", args=[self.invitation.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"%PDF"))

    @patch("applications.investors.views.send_email_brevo")
    def test_send_attaches_the_same_pdf_as_the_download(self, send_email):
        self.client.force_login(self.manager)
        self.client.post(
            reverse("investors:invitation_send", args=[self.invitation.pk]),
            {"email": "adjunto@example.test"},
        )
        attachments = send_email.call_args.kwargs["attachments"]
        self.assertEqual(len(attachments), 1)
        name, content = attachments[0]
        self.assertTrue(name.startswith("Invitacion-FondoCapital-"))
        self.assertTrue(name.endswith(".pdf"))
        self.assertTrue(content.startswith(b"%PDF"))
        self.assertGreater(len(content), 100_000)
