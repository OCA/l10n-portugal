import json
import os
from unittest.mock import patch

import requests

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import Form, common
from odoo.tools import mute_logger

from .invoicexpress_mock import mock_request_side_effect, mock_response


@common.tagged("-at_install", "post_install")
class TestInvoiceXpress(common.TransactionCase):
    def setUp(self):
        super().setUp()

        self.company = self.env.company
        pt_country = self.env.ref("base.pt")
        self.company.write(
            {
                "country_id": pt_country.id,
                "account_fiscal_country_id": pt_country.id,
                "invoicexpress_account_name": "ACCOUNT",
                "invoicexpress_api_key": "APIKEY",
            }
        )
        Journal = self.env["account.journal"]
        self.sale_journals = Journal.search(
            [("type", "=", "sale"), ("company_id", "=", self.company.id)]
        )

        self.AccountMove = self.env["account.move"]
        self.ProductProduct = self.env["product.product"]
        self.ResPartner = self.env["res.partner"]
        self.AccountTax = self.env["account.tax"]

        self.productA = self.ProductProduct.create(
            {"name": "Product A", "list_price": "2.0"}
        )
        self.productB = self.ProductProduct.create(
            {"name": "Product B", "list_price": "3.0"}
        )

        self.pt_country = self.env.ref("base.pt")
        self.partnerA = self.ResPartner.create(
            {
                "name": "Customer A",
                "country_id": self.pt_country.id,
                "city": "Porto",
                "zip": "2000-555",
                "vat": "PT501442510",
            }
        )

    def test_res_partner__prepare_invoicexpress_vals(self):
        partner_PT = self.partnerA.copy({"country_id": self.env.ref("base.pt").id})
        partner_PT_vals = partner_PT._prepare_invoicexpress_vals()
        self.assertEqual(
            partner_PT_vals["language"], "pt", "Address in Portugal uses pt language"
        )
        partner_ES = self.partnerA.copy({"country_id": self.env.ref("base.es").id})
        partner_ES_vals = partner_ES._prepare_invoicexpress_vals()
        self.assertEqual(
            partner_ES_vals["language"], "es", "Address in Spain uses es language"
        )
        partner_FR = self.partnerA.copy({"country_id": self.env.ref("base.fr").id})
        partner_FR_vals = partner_FR._prepare_invoicexpress_vals()
        self.assertEqual(
            partner_FR_vals["language"],
            "en",
            "Address not in Spain or Portugal uses en language",
        )

    def test_010_get_config_and_base_url(self):
        API = self.env["l10n_pt.fiscal.provider"]._get_provider("invoicexpress")
        url = API._build_url(API._get_config(self.sale_journals[0]), "dummy.json")
        self.assertEqual(url, "https://ACCOUNT.app.invoicexpress.com/dummy.json")

    @patch.object(requests, "request")
    def test_100_create_invoicexpress_tax(self, mock_request):
        mock_request.return_value = mock_response(
            {
                "tax": {
                    "id": 12345,
                    "name": "IVA23",
                    "value": 23.0,
                    "region": "PT",
                    "default_tax": 1,
                }
            }
        )
        taxA = self._make_invoice_tax("IVA23", 23)
        taxA.action_invoicexpress_tax_create(journal=self.sale_journals[0])
        self.assertEqual(taxA.invoicexpress_id, "12345")

    @patch("requests.request")
    def test_101_create_invoicexpress_invoice(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, tax)
        self.company.write(
            {
                "invoicexpress_account_name": "SALES",
                "invoicexpress_api_key": "SALES-KEY",
            }
        )
        invoice.action_post()
        self.assertEqual(invoice.l10n_pt_doc_type, "FR")
        self.assertEqual(invoice.l10n_pt_doc_id, "12345678")
        self.assertEqual(invoice.name, "FR MYSEQ/123")
        self.assertNotIn("tax_exemption", self._get_sent_invoice(mock_request))
        self.assertTrue(mock_request.call_args_list)
        for call in mock_request.call_args_list:
            self.assertTrue(
                call.args[1].startswith("https://SALES.app.invoicexpress.com/"),
                call.args[1],
            )
            self.assertEqual(call.kwargs["params"]["api_key"], "SALES-KEY")

    @patch("requests.request")
    def test_invoice_without_invoice_date_still_issues(self, mock_request):
        """Confirming without an invoice date issues with the effective dates."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, invoice_date=False)
        invoice.action_post()
        self.assertTrue(invoice.l10n_pt_doc_id)
        payload = self._get_sent_invoice(mock_request)
        self.assertEqual(payload["date"], invoice.invoice_date.strftime("%d/%m/%Y"))
        self.assertEqual(
            payload["due_date"], invoice.invoice_date_due.strftime("%d/%m/%Y")
        )

    @patch("requests.request")
    def test_same_exemption_sent_at_document_level(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        tax_a = self._make_invoice_tax("Exempt A", 0, reason="M07")
        tax_b = self._make_invoice_tax("Exempt B", 0, reason="M07")
        taxable = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax_a, tax_b, taxable)
        self.assertEqual(invoice.invoicexpress_tax_exemption, "M07")
        invoice.action_post()
        payload = self._get_sent_invoice(mock_request)
        self.assertEqual(payload["tax_exemption"], "M07")
        self.assertEqual(len(payload["items"]), 3)

    @patch("requests.request")
    def test_mixed_exemptions_block_before_provider_request(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        tax_a = self._make_invoice_tax("Exempt A", 0, reason="M07")
        tax_b = self._make_invoice_tax("Exempt B", 0, reason="M16")
        taxable = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax_a, tax_b, taxable)
        with self.assertRaisesRegex(UserError, "M07, M16"):
            invoice.action_post()
        mock_request.assert_not_called()

    @patch("requests.request")
    def test_invoice_rejects_negative_lines_before_http(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, tax)
        lines = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )
        lines[0].price_unit = 10
        second_line = lines[1]
        for negative in (
            {"price_unit": -1, "quantity": 1},
            {"price_unit": 1, "quantity": -1},
        ):
            with self.subTest(negative=negative):
                second_line.write(negative)
                self.assertGreater(invoice.amount_total, 0)
                with (
                    self.assertRaisesRegex(
                        UserError,
                        "InvoiceXpress does not accept a negative unit price "
                        "or quantity",
                    ),
                    self.env.cr.savepoint(),
                ):
                    invoice.action_post()
                self.assertEqual(invoice.state, "draft")
        mock_request.assert_not_called()

    @patch("requests.request")
    def test_debit_note_links_invoicexpress_original(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        origin = self._make_invoice_with_taxes(tax)
        origin.action_post()
        origin_doc_id = origin.l10n_pt_doc_id
        mock_request.reset_mock()

        wizard = (
            self.env["account.debit.note"]
            .with_context(active_model="account.move", active_ids=origin.ids)
            .create({"copy_lines": True, "reason": "Adjustment"})
        )
        action = wizard.create_debit()
        debit = self.env["account.move"].browse(action["res_id"])
        debit.action_post()

        self.assertEqual(debit.l10n_pt_doc_type, "ND")
        self.assertEqual(debit.l10n_pt_doc_id, "87654321")
        self.assertEqual(debit.name, "ND MYSEQ/456")
        create_call = next(
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and call.args[1].endswith("/debit_notes.json")
        )
        data = json.loads(create_call.kwargs["data"])
        self.assertEqual(data["invoice"]["owner_invoice_id"], origin_doc_id)
        self.assertNotIn("raw_owner_invoice", data["invoice"])
        self.assertNotIn("raw_owner_invoice", data)
        finalize_call = next(
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT"
            and "/debit_notes/87654321/change-state.json" in call.args[1]
        )
        self.assertEqual(
            json.loads(finalize_call.kwargs["data"]),
            {"invoice": {"state": "finalized"}},
        )

    @patch("requests.request")
    def test_debit_note_external_original_uses_raw_reference(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        move_form = Form(self.AccountMove.with_context(default_move_type="out_invoice"))
        move_form.invoice_date = fields.Date.today()
        move_form.partner_id = self.partnerA
        tax = self._make_invoice_tax("IVA23", 23)
        with move_form.invoice_line_ids.new() as line:
            line.product_id = self.productA
            line.tax_ids.clear()
            line.tax_ids.add(tax)
        origin = move_form.save()
        origin.action_post()
        origin_name = origin.name
        self.assertFalse(origin.l10n_pt_doc_id)

        journal = origin.journal_id
        journal.write(
            {
                "l10n_pt_doc_provider_id": self.env["l10n_pt.fiscal.provider"]
                .search([("code", "=", "invoicexpress")], limit=1)
                .id,
                "invoicexpress_doc_type": "invoice_receipt",
            }
        )
        mock_request.reset_mock()
        wizard = (
            self.env["account.debit.note"]
            .with_context(active_model="account.move", active_ids=origin.ids)
            .create(
                {
                    "copy_lines": True,
                    "reason": "Adjustment",
                    "journal_id": journal.id,
                }
            )
        )
        action = wizard.create_debit()
        debit = self.env["account.move"].browse(action["res_id"])
        debit.action_post()

        self.assertEqual(debit.l10n_pt_doc_type, "ND")
        create_call = next(
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and call.args[1].endswith("/debit_notes.json")
        )
        data = json.loads(create_call.kwargs["data"])
        self.assertEqual(data["invoice"]["raw_owner_invoice"], origin_name)
        self.assertNotEqual(data["invoice"]["raw_owner_invoice"], debit.ref)
        self.assertNotIn("owner_invoice_id", data["invoice"])

    @patch("requests.request")
    def test_invoice_settles_on_payment(self, mock_request):
        """A fully paid invoice marks the remote document as settled."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        invoice.action_post()
        mock_request.reset_mock()

        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"amount": invoice.amount_total})
        )
        wizard.action_create_payments()

        invoice.invalidate_recordset()
        self.assertEqual(invoice.payment_state, "paid")
        settle_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "change-state.json" in call.args[1]
        ]
        self.assertEqual(len(settle_calls), 1)
        self.assertEqual(
            json.loads(settle_calls[0].kwargs["data"]),
            {"invoice": {"state": "settled"}},
        )

    @patch("requests.request")
    def test_settings_test_connection_reports_success(self, mock_request):
        """The Settings test button reports a successful connection."""
        mock_request.side_effect = mock_request_side_effect
        settings = self.env["res.config.settings"].create({})
        action = settings.action_l10n_pt_invoicexpress_test_connection()
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(action["params"]["type"], "success")
        self.assertTrue(
            any("taxes.json" in call.args[1] for call in mock_request.call_args_list)
        )

    @patch("requests.request")
    def test_settings_test_connection_warns_without_credentials(self, mock_request):
        """Missing company credentials surface as a warning, not a call."""
        self.company.write({"invoicexpress_api_key": False})
        settings = self.env["res.config.settings"].create({})
        action = settings.action_l10n_pt_invoicexpress_test_connection()
        self.assertEqual(action["params"]["type"], "warning")
        mock_request.assert_not_called()

    @patch("requests.request")
    def test_legacy_vat_moss_settles_on_its_remote_endpoint(self, mock_request):
        """A migrated VAT MOSS document settles through vat_moss_* URLs."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        invoice.action_post()
        invoice.write(
            {
                "l10n_pt_doc_type": "FT",
                "invoicexpress_remote_doc_type": "vat_moss_invoice",
            }
        )
        mock_request.reset_mock()

        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"amount": invoice.amount_total})
        )
        wizard.action_create_payments()

        settle_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "change-state.json" in call.args[1]
        ]
        self.assertEqual(len(settle_calls), 1)
        self.assertIn("/vat_moss_invoices/", settle_calls[0].args[1])

    def _make_invoice_with_taxes(self, *taxes, invoice_date=True):
        provider = self.env["l10n_pt.fiscal.provider"].search(
            [("code", "=", "invoicexpress")], limit=1
        )
        self.assertTrue(provider)
        self.sale_journals.write(
            {
                "l10n_pt_doc_provider_id": provider.id,
                "invoicexpress_doc_type": "invoice_receipt",
            }
        )
        move_form = Form(self.AccountMove.with_context(default_move_type="out_invoice"))
        if invoice_date:
            move_form.invoice_date = fields.Date.today()
        move_form.partner_id = self.partnerA
        for tax in taxes:
            with move_form.invoice_line_ids.new() as line:
                line.product_id = self.productA
                line.tax_ids.clear()
                line.tax_ids.add(tax)
        return move_form.save()

    def _make_invoice_tax(self, name, amount, reason=False):
        tax_group = self.env["account.tax.group"].create(
            {
                "name": f"{name} group",
                "country_id": self.pt_country.id,
                "l10n_pt_tax_region": "PT",
            }
        )
        return self.AccountTax.create(
            {
                "name": name,
                "type_tax_use": "sale",
                "amount": amount,
                "amount_type": "percent",
                "country_id": self.pt_country.id,
                "tax_group_id": tax_group.id,
                "l10n_pt_tax_exemption_reason": reason,
            }
        )

    def _get_sent_invoice(self, mock_request):
        return next(
            json.loads(call.kwargs["data"])["invoice"]
            for call in mock_request.call_args_list
            if call.args[0] == "POST"
            and call.args[1].endswith("/invoice_receipts.json")
        )


@common.tagged("-standard", "-at_install", "post_install", "invoicexpress_live")
class TestInvoiceXpressLive(common.TransactionCase):
    @mute_logger(
        "odoo.addons.l10n_pt_account_invoicexpress.models.account_invoicexpress",
        "urllib3.connectionpool",
    )
    def test_list_taxes(self):
        """A configured journal can authenticate and read the remote tax list."""
        account_name = os.environ.get("INVOICEXPRESS_ACCOUNT_NAME")
        api_key = os.environ.get("INVOICEXPRESS_API_KEY")
        company_vat = os.environ.get("INVOICEXPRESS_COMPANY_VAT")
        if not account_name or not api_key or not company_vat:
            self.skipTest(
                "Set INVOICEXPRESS_ACCOUNT_NAME, INVOICEXPRESS_API_KEY "
                "and INVOICEXPRESS_COMPANY_VAT to run this live test."
            )
        company = self.env.company
        pt_country = self.env.ref("base.pt")
        company.write(
            {
                "country_id": pt_country.id,
                "account_fiscal_country_id": pt_country.id,
                "vat": company_vat,
                "invoicexpress_account_name": account_name,
                "invoicexpress_api_key": api_key,
            }
        )
        journal = self.env["account.journal"].create(
            {
                "name": "InvoiceXpress Live Test",
                "type": "sale",
                "company_id": company.id,
            }
        )
        provider = self.env["l10n_pt.fiscal.provider"]._get_provider("invoicexpress")
        try:
            response = provider._call(journal, "taxes.json", raise_errors=False)
        except ValueError:
            raise AssertionError("InvoiceXpress did not return valid JSON.") from None
        except requests.RequestException:
            raise AssertionError("Could not connect to InvoiceXpress.") from None
        self.assertEqual(
            response.status_code, 200, "InvoiceXpress tax list request failed."
        )
        try:
            payload = response.json()
        except ValueError:
            raise AssertionError("InvoiceXpress did not return valid JSON.") from None
        self.assertIsInstance(
            payload.get("taxes") if isinstance(payload, dict) else None, list
        )
