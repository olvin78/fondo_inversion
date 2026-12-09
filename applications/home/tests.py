from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from applications.funds.models import Fund, FundPosition
from applications.home.services.map_data import build_map_data
from applications.investors.models import Investor, InvestorFund
from applications.investors.services.ibkr_map import parse_map_snapshot


FLEX = b"""<FlexQueryResponse><FlexStatements><FlexStatement toDate="20261208">
<AccountInformation currency="EUR"/>
<OpenPositions>
<OpenPosition symbol="SAP" conid="1" description="SAP" isin="US8030542042"
    position="2" currency="USD" positionValue="250" fxRateToBase="0.8"/>
<OpenPosition symbol="ETF" conid="2" description="ETF" isin="IE00B4L5Y983"
    position="1" currency="EUR" positionValue="100" fxRateToBase="1"/>
<OpenPosition symbol="SHORT" conid="3" isin="US0000000001"
    position="-1" currency="USD" positionValue="-100" fxRateToBase="0.8"/>
</OpenPositions>
</FlexStatement></FlexStatements></FlexQueryResponse>"""


class FundMapTests(TestCase):
    def setUp(self):
        self.fund = Fund.objects.create(name="Fondo Capital")
        self.other = Fund.objects.create(name="Otro fondo")
        user_model = get_user_model()
        self.manager = user_model.objects.create_user(username="gestor-mapa", is_staff=True)
        self.investor = Investor.objects.create(user=user_model.objects.create_user(username="cliente-mapa"))
        self.url = reverse("home:map")

    def test_map_reads_flex_values_in_base_currency_without_creating_positions(self):
        snapshot = parse_map_snapshot(FLEX)
        self.assertEqual(snapshot["currency"], "EUR")
        self.assertEqual(snapshot["positions"][0]["country_iso"], "DE")
        self.assertEqual(snapshot["positions"][0]["amount"], Decimal("200"))
        with patch("applications.home.services.map_data.latest_map_snapshot", return_value=snapshot):
            data = build_map_data(self.fund)
        self.assertEqual(data["stats"]["positions"], 2)
        self.assertEqual(data["stats"]["countries"], 2)
        self.assertAlmostEqual(sum(e["weight"] for e in data["positions"]), 100)
        self.assertEqual(data["positions"][0]["weight"], 66.6667)
        self.assertFalse(FundPosition.objects.exists())

    def test_view_checks_fund_access_and_hides_exact_values_from_clients(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.investor.user)
        with patch("applications.home.services.map_data.latest_map_snapshot") as reader:
            response = self.client.get(self.url)
            self.assertEqual(response.context["map_data"]["positions"], [])
            self.assertEqual(self.client.get(self.url, {"fund": self.fund.pk}).status_code, 404)
            reader.assert_not_called()
        InvestorFund.objects.create(investor=self.investor, fund=self.fund, participations=1)
        with patch("applications.home.services.map_data.latest_map_snapshot", side_effect=lambda: parse_map_snapshot(FLEX)):
            self.assertEqual(self.client.get(self.url, {"fund": self.other.pk}).status_code, 404)
            response = self.client.get(self.url)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response.headers["Cache-Control"])
            position = response.context["map_data"]["positions"][0]
            self.assertTrue({"quantity", "amount", "currency"}.isdisjoint(position))
            self.client.force_login(self.manager)
            response = self.client.get(self.url)
            self.assertEqual(response.context["map_data"]["positions"][0]["amount"], 200)
