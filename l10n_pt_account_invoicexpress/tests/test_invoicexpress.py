import json
import os
from io import BytesIO
from unittest.mock import Mock, patch

import requests

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import Form, common
from odoo.tools import mute_logger
from odoo.tools.pdf import PdfFileReader, PdfFileWriter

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
        # The PDF retry budget is real in production but must not slow
        # tests down.
        self.env = self.env(context=dict(self.env.context, l10n_pt_pdf_retry_delay=0))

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
        self.assertEqual(invoice.l10n_pt_doc_id, str(10000000 + invoice.id))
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
    def test_pdf_download_waits_for_print_action(self, mock_request):
        """With the manual invoice PDF policy, posting issues the
        document without fetching its PDF; printing fetches it."""
        mock_request.side_effect = mock_request_side_effect
        provider = self.env["l10n_pt.fiscal.provider"]._get_provider("invoicexpress")
        provider.invoice_policy = "manual"
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        invoice.action_post()
        self.assertTrue(invoice.l10n_pt_doc_id)
        self.assertFalse(invoice.invoice_pdf_report_id)

        def pdf_calls():
            return [
                call
                for call in mock_request.call_args_list
                if "api/pdf" in call.args[1]
            ]

        self.assertFalse(pdf_calls())
        invoice.action_print_pdf()
        self.assertTrue(pdf_calls())

    @patch("requests.request")
    def test_automatic_pdf_policy_fetches_at_posting(self, mock_request):
        """With the default automatic policy, posting polls the provider
        PDF right after issuance and stores the certified copy."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        with self._download_pdf():
            invoice.action_post()
        self.assertTrue(invoice.l10n_pt_doc_id)
        pdf_calls = [
            call for call in mock_request.call_args_list if "api/pdf" in call.args[1]
        ]
        self.assertTrue(pdf_calls)
        self.assertTrue(invoice.invoice_pdf_report_id)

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
    def test_text_lines_issue_as_zero_price_items(self, mock_request):
        """Sections and notes reach InvoiceXpress as zero-price items."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        invoice.write(
            {
                "invoice_line_ids": [
                    Command.create(
                        {
                            "display_type": "line_section",
                            "name": "Adiantamentos",
                        }
                    ),
                    Command.create(
                        {
                            "display_type": "line_note",
                            # Line names are HTML: entities and markup
                            # must not leak into the API payload.
                            "name": (
                                "<p>Advance payment of 157.44&nbsp;€ "
                                "already <b>invoiced</b></p>"
                            ),
                        }
                    ),
                ]
            }
        )
        lines = invoice.invoice_line_ids
        lines.filtered(lambda line: line.display_type == "line_section").sequence = 1
        lines.filtered(lambda line: line.display_type == "product").sequence = 2
        lines.filtered(lambda line: line.display_type == "line_note").sequence = 3
        invoice.action_post()
        items = self._get_sent_invoice(mock_request)["items"]
        self.assertEqual(len(items), 3)
        section_item, product_item, note_item = items
        for item in (section_item, note_item):
            self.assertEqual(item["name"], "Text")
            self.assertEqual(item["unit_price"], 0)
            self.assertEqual(item["quantity"], 1)
            self.assertEqual(item["tax"], {"name": "IVA23", "value": 23})
        self.assertEqual(section_item["description"], "Adiantamentos")
        self.assertEqual(
            note_item["description"], "Advance payment of 157.44 € already invoiced"
        )
        self.assertEqual(product_item["unit_price"], 2.0)

    @patch("requests.request")
    def test_manual_currency_rate_is_sent(self, mock_request):
        """A manually overridden invoice rate reaches the payload."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        journal = self.sale_journals[0]
        provider = self.env["l10n_pt.fiscal.provider"].search(
            [("code", "=", "invoicexpress")], limit=1
        )
        journal.write(
            {
                "l10n_pt_doc_provider_id": provider.id,
                "invoicexpress_doc_type": "invoice_receipt",
            }
        )
        usd = self.env.ref("base.USD")
        # The foreign-currency premise needs a non-USD company; test
        # databases default the main company to USD.
        self.company.currency_id = self.env.ref("base.EUR")
        invoice = self.AccountMove.create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partnerA.id,
                "journal_id": journal.id,
                "invoice_date": fields.Date.today(),
                "currency_id": usd.id,
                "invoice_currency_rate": 2.0,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": self.productA.id,
                            "name": "Product A",
                            "quantity": 1,
                            "price_unit": 2.0,
                            "tax_ids": [Command.set([tax.id])],
                        }
                    )
                ],
            }
        )
        invoice.action_post()
        payload = self._get_sent_invoice(mock_request)
        self.assertEqual(payload["currency_code"], "USD")
        self.assertEqual(payload["rate"], "2.0")
        product_line = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )[:1]
        self.assertEqual(
            payload["items"][0]["unit_price"],
            product_line.price_unit / 2.0,
        )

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
        self.assertEqual(debit.l10n_pt_doc_id, str(10000000 + debit.id))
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
            and f"/debit_notes/{debit.l10n_pt_doc_id}/change-state.json" in call.args[1]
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
        # Databases with real configuration may already carry a provider
        # on the default sale journal; strip it so the origin stays an
        # external (non-InvoiceXpress) document.
        origin.journal_id.l10n_pt_doc_provider_id = False
        origin.l10n_pt_doc_provider_id = False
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
    def test_cancel_issued_invoice_voids_remote_document(self, mock_request):
        """Cancelling an issued invoice sends state=canceled with the reason."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        invoice.action_post()
        self.assertTrue(invoice.l10n_pt_doc_id)
        mock_request.reset_mock()

        invoice.with_context(
            l10n_pt_doc_cancel_reason="Emitida por engano"
        ).button_cancel()

        cancel_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "change-state.json" in call.args[1]
        ]
        self.assertEqual(len(cancel_calls), 1)
        self.assertIn("/invoice_receipts/", cancel_calls[0].args[1])
        self.assertEqual(
            json.loads(cancel_calls[0].kwargs["data"]),
            {"invoice": {"state": "canceled", "message": "Emitida por engano"}},
        )
        # The annulled PDF regenerates asynchronously, so cancelling
        # does not attempt the immediate fetch that would answer 202;
        # Print retrieves it later on demand.
        pdf_calls = [
            call for call in mock_request.call_args_list if "api/pdf" in call.args[1]
        ]
        self.assertFalse(pdf_calls)

    @patch("requests.request")
    def test_cancel_fiscal_document_row_voids_only_that_document(self, mock_request):
        """Anular on an invoice's fiscal document row voids that remote
        document; the invoice itself stays posted."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        invoice.action_post()
        document = self.env["l10n_pt.fiscal.document"].search(
            [("related_ref", "=", f"account.move,{invoice.id}")], limit=1
        )
        self.assertEqual(document.state, "done")
        mock_request.reset_mock()

        document.cancel_reason = "Emitida por engano"
        document.action_l10n_pt_cancel_document()

        cancel_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "change-state.json" in call.args[1]
        ]
        self.assertEqual(len(cancel_calls), 1)
        self.assertIn(
            f"/{document.remote_id}/change-state.json", cancel_calls[0].args[1]
        )
        payload = json.loads(cancel_calls[0].kwargs["data"])["invoice"]
        self.assertEqual(payload["state"], "canceled")
        self.assertEqual(payload["message"], "Emitida por engano")
        document.invalidate_recordset()
        invoice.invalidate_recordset()
        self.assertEqual(document.state, "cancel")
        self.assertEqual(invoice.state, "posted")

    @patch("requests.request")
    def test_provider_timeout_surfaces_retryable_error(self, mock_request):
        """Confirming an invoice while InvoiceXpress is unreachable
        fails with a clean retryable error — not an internal server
        error — and leaves the invoice in draft for a later retry."""
        mock_request.side_effect = requests.exceptions.ReadTimeout(
            "HTTPSConnectionPool: Read timed out. (read timeout=15)"
        )
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)

        with self.assertRaises(UserError) as raised:
            invoice.action_post()

        self.assertIn("Could not connect to InvoiceXpress", str(raised.exception))
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "draft")
        self.assertFalse(invoice.l10n_pt_doc_id)

    @patch("requests.request")
    def test_draft_print_previews_invoicexpress_render(self, mock_request):
        """Printing a draft invoice downloads the InvoiceXpress draft
        render instead of the native report; editing and printing again
        updates the same remote draft rather than minting a new one."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)

        with self._download_pdf():
            action = invoice.action_print_pdf()
        invoice.invalidate_recordset()

        self.assertEqual(action["type"], "ir.actions.act_url")
        self.assertTrue(invoice.invoicexpress_draft_id)
        creates = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST"
            and call.args[1].endswith("/invoice_receipts.json")
        ]
        self.assertEqual(len(creates), 1)
        attachment = self.env["ir.attachment"].search(
            [
                ("res_model", "=", "account.move"),
                ("res_id", "=", invoice.id),
                ("name", "=", "draft-preview.pdf"),
            ]
        )
        self.assertTrue(attachment)
        self.assertIn(f"/web/content/{attachment.id}", action["url"])
        first_content = attachment.raw
        mock_request.reset_mock()

        # Editing the invoice and printing again refreshes the remote
        # draft in place and rewrites the same preview attachment.
        invoice.invoice_line_ids[0].quantity = 5
        with self._download_pdf(self._make_pdf(300)):
            invoice.action_print_pdf()
        updates = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT"
            and f"/invoice_receipts/{invoice.invoicexpress_draft_id}.json"
            in call.args[1]
        ]
        self.assertEqual(len(updates), 1)
        sent = json.loads(updates[0].kwargs["data"])["invoice"]
        self.assertEqual(sent["items"][0]["quantity"], 5)
        creates = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST"
            and call.args[1].endswith("/invoice_receipts.json")
        ]
        self.assertFalse(creates)
        invoice.invalidate_recordset()
        attachment.invalidate_recordset()
        self.assertNotEqual(attachment.raw, first_content)

    @patch("requests.request")
    def test_draft_preview_finalizes_in_place_on_post(self, mock_request):
        """Posting a previewed invoice finalizes the existing remote
        draft instead of creating a second document."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        with self._download_pdf():
            invoice.action_print_pdf()
        invoice.invalidate_recordset()
        draft_id = invoice.invoicexpress_draft_id
        self.assertTrue(draft_id)
        mock_request.reset_mock()

        invoice.action_post()

        invoice.invalidate_recordset()
        self.assertEqual(invoice.l10n_pt_doc_id, draft_id)
        self.assertFalse(invoice.invoicexpress_draft_id)
        self.assertTrue(invoice.l10n_pt_doc_number)
        creates = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST"
            and call.args[1].endswith("/invoice_receipts.json")
        ]
        self.assertFalse(creates)
        finalize = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT"
            and f"/invoice_receipts/{draft_id}/change-state.json" in call.args[1]
            and json.loads(call.kwargs["data"])["invoice"]["state"] == "finalized"
        ]
        self.assertEqual(len(finalize), 1)

    @patch("requests.request")
    def test_draft_cancel_and_delete_propagate_to_invoicexpress(self, mock_request):
        """Cancelling or deleting a previewed draft invoice deletes the
        remote draft through the API."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        cancelled = self._make_invoice_with_taxes(tax)
        deleted = self._make_invoice_with_taxes(tax)
        with self._download_pdf():
            cancelled.action_print_pdf()
            deleted.action_print_pdf()
        cancelled.invalidate_recordset()
        deleted.invalidate_recordset()
        cancelled_draft = cancelled.invoicexpress_draft_id
        deleted_draft = deleted.invoicexpress_draft_id
        mock_request.reset_mock()

        cancelled.button_cancel()
        deleted.unlink()

        deleted_states = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT"
            and "change-state.json" in call.args[1]
            and json.loads(call.kwargs["data"])["invoice"]["state"] == "deleted"
        ]
        targets = [call.args[1] for call in deleted_states]
        self.assertTrue(
            any(
                f"/invoice_receipts/{cancelled_draft}/change-state.json" in url
                for url in targets
            )
        )
        self.assertTrue(
            any(
                f"/invoice_receipts/{deleted_draft}/change-state.json" in url
                for url in targets
            )
        )
        cancelled.invalidate_recordset()
        self.assertFalse(cancelled.invoicexpress_draft_id)

    def _make_ft_invoice(self, *taxes):
        """An FT invoice: plain invoices are the ones receipts liquidate."""
        return self._make_invoice_with_taxes(*taxes, doc_type="invoice")

    def _pay(self, invoices, amount=None, group=False):
        """Register and post a payment settling ``invoices``.

        The register wizard posts the payment before reconciling it;
        the receipt is issued when the partial reconciles link the
        payment to the issued invoice, inside this call. ``group``
        maps to the wizard's Group Payments option.
        """
        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=invoices.ids)
            .create({})
        )
        if amount is not None:
            wizard.amount = amount
        if group:
            wizard.group_payment = True
        wizard.with_context(dont_redirect_to_payments=True).action_create_payments()
        return self.env["account.payment"].search(
            [("partner_id", "=", invoices[0].partner_id.id)],
            order="id desc",
            limit=1,
        )

    @staticmethod
    def _receipt_calls(mock_request):
        return [
            call
            for call in mock_request.call_args_list
            if "partial_payments.json" in call.args[1]
        ]

    @patch("requests.request")
    def test_receipt_automation_can_be_disabled(self, mock_request):
        """With automatic receipts off, paying an issued FT invoice
        reconciles normally without requesting an InvoiceXpress receipt."""
        mock_request.side_effect = mock_request_side_effect
        self.assertTrue(self.company.invoicexpress_auto_receipt)
        self.company.invoicexpress_auto_receipt = False
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        self.assertEqual(invoice.l10n_pt_doc_type, "FT")
        mock_request.reset_mock()

        payment = self._pay(invoice)
        payment.invalidate_recordset()

        self.assertIn(payment.state, ("paid", "reconciled"))
        self.assertFalse(payment.l10n_pt_doc_id)
        self.assertFalse(self._receipt_calls(mock_request))

    @patch("requests.request")
    def test_payment_issues_receipt_for_settled_invoice(self, mock_request):
        """Paying an issued FT invoice receipts it through a partial payment."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        self.assertEqual(invoice.l10n_pt_doc_type, "FT")

        payment = self._pay(invoice)
        payment.invalidate_recordset()

        self.assertIn(payment.state, ("paid", "reconciled"))
        self.assertEqual(payment.l10n_pt_doc_type, "RG")
        self.assertTrue(payment.l10n_pt_doc_id)
        self.assertTrue(payment.l10n_pt_doc_number.startswith("RG MYSEQ/"))
        calls = self._receipt_calls(mock_request)
        self.assertEqual(len(calls), 1)
        self.assertIn(
            f"documents/{invoice.l10n_pt_doc_id}/partial_payments.json",
            calls[0].args[1],
        )
        payload = json.loads(calls[0].kwargs["data"])["partial_payment"]
        self.assertEqual(payload["amount"], invoice.amount_total)
        self.assertEqual(payload["payment_date"], payment.date.strftime("%d/%m/%Y"))
        self.assertEqual(payload["payment_mechanism"], "TB")
        fiscal_document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search([("related_ref", "=", f"{payment._name},{payment.id}")])
        )
        self.assertEqual(fiscal_document.document_kind, "receipt")
        self.assertEqual(fiscal_document.doc_type, "RG")
        self.assertEqual(fiscal_document.amount_total, invoice.amount_total)

    @patch("requests.request")
    def test_partial_payment_receipts_applied_amount(self, mock_request):
        """A partial payment receipts only the amount applied to the invoice."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()

        payment = self._pay(invoice, amount=1.0)
        payment.invalidate_recordset()

        self.assertTrue(payment.l10n_pt_doc_id)
        payload = json.loads(self._receipt_calls(mock_request)[0].kwargs["data"])[
            "partial_payment"
        ]
        self.assertEqual(payload["amount"], 1.0)
        self.assertLess(payload["amount"], invoice.amount_total)

    @patch("requests.request")
    def test_payment_settling_several_invoices_receipts_each(self, mock_request):
        """One payment covering two invoices issues one receipt per
        invoice, each for the amount applied to its invoice."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice1 = self._make_ft_invoice(tax)
        invoice2 = self._make_ft_invoice(tax)
        (invoice1 | invoice2).action_post()

        payment = self._pay(invoice1 | invoice2, group=True)
        payment.invalidate_recordset()

        self.assertTrue(payment.l10n_pt_doc_id)
        calls = self._receipt_calls(mock_request)
        self.assertEqual(len(calls), 2)
        receipted_invoices = {
            int(call.args[1].split("documents/")[1].split("/")[0]) for call in calls
        }
        self.assertEqual(
            receipted_invoices,
            {int(invoice1.l10n_pt_doc_id), int(invoice2.l10n_pt_doc_id)},
        )
        rows = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [
                    ("related_ref", "=", f"{payment._name},{payment.id}"),
                    ("document_kind", "=", "receipt"),
                ]
            )
        )
        self.assertEqual(len(rows), 2)

    @patch("requests.request")
    def test_cancel_payment_voids_every_remote_receipt(self, mock_request):
        """Cancelling a multi-invoice payment annuls every receipt."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice1 = self._make_ft_invoice(tax)
        invoice2 = self._make_ft_invoice(tax)
        (invoice1 | invoice2).action_post()
        payment = self._pay(invoice1 | invoice2, group=True)
        payment.invalidate_recordset()
        self.assertTrue(payment.l10n_pt_doc_id)
        mock_request.reset_mock()

        payment.action_cancel()
        payment.invalidate_recordset()

        self.assertEqual(payment.state, "canceled")
        cancel_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "receipts/" in call.args[1]
        ]
        self.assertEqual(len(cancel_calls), 2)

    @patch("requests.request")
    def test_fr_invoice_cannot_be_receipted(self, mock_request):
        """An FR invoice is paid at issuance; a payment settling it
        gets no receipt and reconciles normally."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        invoice.action_post()
        self.assertEqual(invoice.l10n_pt_doc_type, "FR")

        payment = self._pay(invoice)
        payment.invalidate_recordset()

        self.assertIn(payment.state, ("paid", "reconciled"))
        self.assertFalse(payment.l10n_pt_doc_id)
        self.assertFalse(self._receipt_calls(mock_request))

    @patch("requests.request")
    def test_cancel_payment_voids_remote_receipt(self, mock_request):
        """Cancelling the payment annuls the remote receipt first."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        payment = self._pay(invoice)
        payment.invalidate_recordset()
        self.assertTrue(payment.l10n_pt_doc_id)
        mock_request.reset_mock()

        payment.action_cancel()
        payment.invalidate_recordset()

        self.assertEqual(payment.state, "canceled")
        cancel_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "receipts/" in call.args[1]
        ]
        self.assertEqual(len(cancel_calls), 1)
        self.assertIn(
            f"receipts/{payment.l10n_pt_doc_id or '23456789'}/change-state.json",
            cancel_calls[0].args[1],
        )
        self.assertEqual(
            json.loads(cancel_calls[0].kwargs["data"]),
            {"receipt": {"state": "canceled", "message": "Anulado no Odoo"}},
        )

    def _make_pdf(self, size=200):
        """Return the bytes of a valid one-page blank PDF."""
        buffer = BytesIO()
        writer = PdfFileWriter()
        writer.add_blank_page(size, size)
        writer.write(buffer)
        return buffer.getvalue()

    def _download_pdf(self, pdf=None):
        """Patch the signed-URL download to serve a blank PDF page."""
        return patch(
            "requests.get",
            return_value=Mock(status_code=200, content=pdf or self._make_pdf()),
        )

    @patch("requests.request")
    def test_print_receipt_downloads_pdf_and_pins_preview(self, mock_request):
        """Printing the payment downloads the receipt PDF and pins it
        as the record's main attachment preview."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        payment = self._pay(invoice)
        payment.invalidate_recordset()
        self.assertTrue(payment.l10n_pt_doc_id)
        mock_request.reset_mock()

        with self._download_pdf():
            action = payment.action_l10n_pt_print_pdf()
        payment.invalidate_recordset()

        self.assertEqual(action["type"], "ir.actions.act_url")
        attachment = payment.message_main_attachment_id
        self.assertTrue(attachment)
        self.assertEqual(attachment.name, f"{payment.l10n_pt_doc_number}.pdf")
        self.assertIn(f"/web/content/{attachment.id}", action["url"])
        fiscal_document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search([("related_ref", "=", f"{payment._name},{payment.id}")])
        )
        self.assertEqual(fiscal_document.pdf_attachment_id, attachment)
        pdf_calls = [
            call for call in mock_request.call_args_list if "api/pdf/" in call.args[1]
        ]
        self.assertEqual(len(pdf_calls), 1)
        self.assertIn(f"api/pdf/{payment.l10n_pt_doc_id}.json", pdf_calls[0].args[1])

    @patch("requests.request")
    def test_print_after_cancel_downloads_annulled_receipt_pdf(self, mock_request):
        """Printing a voided receipt downloads the annulled PDF version
        instead of re-serving the copy cached before the cancel."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        payment = self._pay(invoice)
        payment.invalidate_recordset()

        issued_pdf = self._make_pdf(200)
        with self._download_pdf(issued_pdf):
            payment.action_l10n_pt_print_pdf()
        payment.invalidate_recordset()
        issued_attachment = payment.message_main_attachment_id
        self.assertEqual(bytes(issued_attachment.raw), issued_pdf)

        payment.action_cancel()
        payment.invalidate_recordset()
        mock_request.reset_mock()

        annulled_pdf = self._make_pdf(300)
        with self._download_pdf(annulled_pdf):
            payment.action_l10n_pt_print_pdf()
        payment.invalidate_recordset()

        # The annulled version was fetched again from the provider and
        # is the pinned preview; the pre-annulment copy stays in the
        # chatter as a detached audit artifact.
        pdf_calls = [
            call for call in mock_request.call_args_list if "api/pdf/" in call.args[1]
        ]
        self.assertEqual(len(pdf_calls), 1)
        annulled_attachment = payment.message_main_attachment_id
        self.assertNotEqual(annulled_attachment, issued_attachment)
        self.assertEqual(bytes(annulled_attachment.raw), annulled_pdf)
        self.assertIn("detached", issued_attachment.name)

    @patch("requests.request")
    def test_print_merges_every_receipt_pdf(self, mock_request):
        """Printing a multi-invoice payment fetches every receipt PDF
        and serves them merged in a single document."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice1 = self._make_ft_invoice(tax)
        invoice2 = self._make_ft_invoice(tax)
        (invoice1 | invoice2).action_post()
        payment = self._pay(invoice1 | invoice2, group=True)
        payment.invalidate_recordset()
        mock_request.reset_mock()

        with self._download_pdf():
            action = payment.action_l10n_pt_print_pdf()
        payment.invalidate_recordset()

        pdf_calls = [
            call for call in mock_request.call_args_list if "api/pdf/" in call.args[1]
        ]
        self.assertEqual(len(pdf_calls), 2)
        attachment = payment.message_main_attachment_id
        self.assertEqual(attachment.name, f"{payment.name}-receipts.pdf")
        self.assertIn(f"/web/content/{attachment.id}", action["url"])
        pages = len(PdfFileReader(BytesIO(attachment.raw)).pages)
        self.assertEqual(pages, 2)
        rows = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search([("related_ref", "=", f"{payment._name},{payment.id}")])
        )
        self.assertTrue(all(row.pdf_attachment_id for row in rows))

    @patch("requests.request")
    def test_cancel_wizard_sends_reason_to_provider(self, mock_request):
        """The Cancel wizard's reason is the annulment message sent
        to InvoiceXpress."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        payment = self._pay(invoice)
        payment.invalidate_recordset()
        mock_request.reset_mock()

        wizard = self.env["l10n_pt.payment.cancel"].create(
            {"payment_ids": payment.ids, "reason": "Pagamento duplicado"}
        )
        wizard.action_cancel()
        payment.invalidate_recordset()

        self.assertEqual(payment.state, "canceled")
        cancel_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "receipts/" in call.args[1]
        ]
        self.assertEqual(len(cancel_calls), 1)
        self.assertEqual(
            json.loads(cancel_calls[0].kwargs["data"]),
            {"receipt": {"state": "canceled", "message": "Pagamento duplicado"}},
        )
        self.assertEqual(payment.l10n_pt_doc_cancel_reason, "Pagamento duplicado")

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
    def test_settings_test_connection_confirms_matching_vat(self, mock_request):
        """A company VAT matching the InvoiceXpress account fiscal id is
        confirmed in the success message, prefix and spaces aside."""
        mock_request.side_effect = mock_request_side_effect
        self.company.vat = "PT 516.094.564"
        settings = self.env["res.config.settings"].create({})
        action = settings.action_l10n_pt_invoicexpress_test_connection()
        self.assertEqual(action["params"]["type"], "success")
        self.assertIn("VAT", action["params"]["message"])

    @patch("requests.request")
    def test_settings_test_connection_warns_on_vat_mismatch(self, mock_request):
        """A company VAT differing from the InvoiceXpress account fiscal
        id warns that documents would be certified under the wrong company."""
        mock_request.side_effect = mock_request_side_effect
        self.company.vat = "PT500000000"
        settings = self.env["res.config.settings"].create({})
        action = settings.action_l10n_pt_invoicexpress_test_connection()
        self.assertEqual(action["params"]["type"], "warning")
        self.assertIn("PT500000000", action["params"]["message"])
        self.assertIn("516094564", action["params"]["message"])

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

    def _make_invoice_with_taxes(
        self, *taxes, invoice_date=True, doc_type="invoice_receipt"
    ):
        provider = self.env["l10n_pt.fiscal.provider"].search(
            [("code", "=", "invoicexpress")], limit=1
        )
        self.assertTrue(provider)
        self.sale_journals.write(
            {
                "l10n_pt_doc_provider_id": provider.id,
                "invoicexpress_doc_type": doc_type,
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
