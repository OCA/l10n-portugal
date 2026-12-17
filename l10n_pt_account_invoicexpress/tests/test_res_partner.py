# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import json
from unittest.mock import patch

from odoo.tests import common

from .invoicexpress_mock import mock_response


def _mock_set_invoicexpress_contact_request(method, url, **kwargs):
    if method == "GET" and "find-by-code" in url:
        return mock_response({}, status_code=404)
    elif method == "POST" and "clients.json" in url:
        return mock_response({"client": {"id": 999, "name": "Test Partner"}})
    return mock_response({})


@common.tagged("post_install", "-at_install")
class TestResPartnerInvoiceXpress(common.TransactionCase):
    def test_contact_detail_sync_can_be_disabled(self):
        """Customer email and phone only sync while contact detail sync is on."""
        company = self.env.company
        company.write(
            {
                "invoicexpress_account_name": "ACCOUNT",
                "invoicexpress_api_key": "APIKEY",
                "account_fiscal_country_id": self.env.ref("base.pt").id,
            }
        )
        self.assertTrue(company.invoicexpress_sync_contact_details)
        journal = self.env["account.journal"].create(
            {
                "name": "Sales",
                "code": "INVXS",
                "type": "sale",
                "company_id": company.id,
            }
        )
        partner = self.env["res.partner"].create(
            {
                "name": "Test Partner",
                "country_id": self.env.ref("base.pt").id,
                "email": "customer@example.com",
                "phone": "+351 212 345 678",
            }
        )

        with patch(
            "requests.request",
            side_effect=_mock_set_invoicexpress_contact_request,
        ) as mock_request:
            partner.set_invoicexpress_contact(journal=journal)
            company.invoicexpress_sync_contact_details = False
            partner.set_invoicexpress_contact(journal=journal)

        payloads = [
            json.loads(call.kwargs["data"])["client"]
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and call.args[1].endswith("/clients.json")
        ]
        self.assertEqual(len(payloads), 2)
        enabled_payload, disabled_payload = payloads
        self.assertEqual(enabled_payload["email"], "customer@example.com")
        self.assertEqual(enabled_payload["phone"], "+351 212 345 678")
        self.assertNotIn("email", disabled_payload)
        self.assertNotIn("phone", disabled_payload)
        self.assertEqual(disabled_payload["name"], "Test Partner")

    def test_set_invoicexpress_contact_is_company_dependent(self):
        """set_invoicexpress_contact writes the code only for the requested company."""
        main_company = self.env.company
        other_company = self.env["res.company"].create(
            {
                "name": "Other Company",
                "country_id": self.env.ref("base.pt").id,
                "invoicexpress_account_name": "ACCOUNT",
                "invoicexpress_api_key": "APIKEY",
            }
        )
        journal = self.env["account.journal"].create(
            {
                "name": "Sales",
                "code": "INVX",
                "type": "sale",
                "company_id": other_company.id,
            }
        )
        partner = self.env["res.partner"].create(
            {
                "name": "Test Partner",
                "country_id": self.env.ref("base.pt").id,
            }
        )

        with patch(
            "requests.request",
            side_effect=_mock_set_invoicexpress_contact_request,
        ):
            partner.set_invoicexpress_contact(journal=journal)

        self.assertEqual(
            partner.with_company(other_company).invoicexpress_code,
            f"ODOO-{partner.id}",
        )
        self.assertFalse(partner.with_company(main_company).invoicexpress_code)
