# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from io import BytesIO
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import common, tagged
from odoo.tools.pdf import PdfFileWriter


@tagged("post_install", "-at_install")
class TestFiscalDocumentSourceGuards(common.TransactionCase):
    """Sources with linked registry rows cannot return to draft or be
    deleted — the registry is an audit trail, not an editable list."""

    def setUp(self):
        super().setUp()
        self.registry = self.env["l10n_pt.fiscal.document"].sudo()

    def _vals(self, source, **overrides):
        return {
            "provider": "fake",
            "company_id": source.company_id.id,
            "doc_type": "FT",
            "document_kind": "invoice",
            "remote_id": f"doc-{source.id}",
            "currency_id": source.company_id.currency_id.id,
        } | overrides

    def _invoice(self):
        journal_domain = [("type", "=", "sale")]
        if "l10n_pt_doc_provider_id" in self.env["account.journal"]._fields:
            # A journal with a legal-document provider would trigger the
            # invoice provider flow on post; these tests only exercise the
            # fiscal document guards.
            journal_domain.append(("l10n_pt_doc_provider_id", "=", False))
        journal = self.env["account.journal"].search(journal_domain, limit=1)
        income = self.env["account.account"].search(
            [("account_type", "in", ("income", "income_other"))], limit=1
        )
        if not journal or not income:
            self.skipTest("No usable sale journal or income account")
        partner = self.env["res.partner"].create({"name": "Test"})
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": journal.id,
                "partner_id": partner.id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": "Test line",
                            "account_id": income.id,
                            "quantity": 1,
                            "price_unit": 10,
                        },
                    )
                ],
            }
        )

    def _payment(self):
        journal = self.env["account.journal"].search([("type", "=", "bank")], limit=1)
        if not journal:
            self.skipTest("No bank journal available")
        partner = self.env["res.partner"].create({"name": "Payment Test"})
        return self.env["account.payment"].create(
            {
                "payment_type": "inbound",
                "partner_type": "customer",
                "amount": 10,
                "journal_id": journal.id,
                "partner_id": partner.id,
            }
        )

    def _make_pdf(self):
        """Return the bytes of a valid one-page blank PDF."""
        buffer = BytesIO()
        writer = PdfFileWriter()
        writer.add_blank_page(200, 200)
        writer.write(buffer)
        return buffer.getvalue()

    def test_move_with_fiscal_document_cannot_return_to_draft(self):
        """A posted move with a linked fiscal document cannot be reset
        to draft — corrections go through credit notes."""
        move = self._invoice()
        move.action_post()
        self.registry._register_document(self._vals(move), source=move)
        with self.assertRaises(UserError):
            move.button_draft()

    def test_fiscal_document_count_keeps_cancelled_rows(self):
        """The smart-button count and list keep cancelled registry rows:
        a voided document stays visible for audit after the source
        document is cancelled."""
        move = self._invoice()
        move.action_post()
        document = self.registry._register_document(self._vals(move), source=move)
        self.assertEqual(move.l10n_pt_fiscal_document_count, 1)
        document.action_cancel()
        move.invalidate_recordset()
        self.assertEqual(move.l10n_pt_fiscal_document_count, 1)
        action = move.action_view_l10n_pt_fiscal_documents()
        self.assertIn(("state", "in", ("done", "cancel")), action["domain"])

    def test_invoice_button_lists_receipt_documents_of_reconciled_payments(
        self,
    ):
        """Receipts are issued by payments, but the invoice's Fiscal
        Documents button also lists the documents of payments that
        settled it."""
        invoice = self._invoice()
        invoice.action_post()
        payment = self._payment()
        payment.invoice_ids = invoice
        payment.action_post()
        self.registry._register_document(
            self._vals(payment, doc_type="RG", document_kind="receipt"),
            source=payment,
        )
        invoice.invalidate_recordset()
        self.assertEqual(invoice.l10n_pt_fiscal_document_count, 1)
        action = invoice.action_view_l10n_pt_fiscal_documents()
        self.assertIn(
            f"account.payment,{payment.id}",
            action["domain"][0][2],
        )

    def test_cancelled_move_with_fiscal_document_cannot_be_deleted(self):
        """A cancelled move keeps its registry rows linked, so it stays
        undeletable — the audit trail must keep a valid related_ref."""
        move = self._invoice()
        move.action_post()
        self.registry._register_document(self._vals(move), source=move)
        move.button_cancel()
        with self.assertRaises(UserError):
            move.unlink()

    def test_move_entry_of_payment_with_fiscal_document_cannot_be_cancelled(
        self,
    ):
        """Cancelling the payment's journal entry would flip the payment
        to canceled without running its own cancel flow — it must be
        rejected; the payment has to be cancelled explicitly."""
        payment = self._payment()
        payment.action_post()
        self.registry._register_document(
            self._vals(payment, doc_type="RG", document_kind="receipt"),
            source=payment,
        )
        with self.assertRaises(UserError):
            payment.move_id.button_cancel()
        payment.invalidate_recordset()
        payment.move_id.invalidate_recordset()
        self.assertEqual(payment.state, "paid")
        self.assertEqual(payment.move_id.state, "posted")

    def test_payment_with_fiscal_document_can_return_to_draft(self):
        """A paid payment can be reset to draft — the transition voids
        the issued document first, and reconfirming issues a new one."""
        payment = self._payment()
        payment.action_post()
        self.registry._register_document(
            self._vals(payment, doc_type="RG", document_kind="receipt"),
            source=payment,
        )
        payment.action_draft()
        self.assertEqual(payment.state, "draft")

    def test_payment_provider_comes_from_linked_invoice_journal(self):
        """A payment settling an invoice uses the provider configured on
        the invoice's sales journal, not its own bank journal."""
        self.env.company.account_fiscal_country_id = self.env.ref("base.pt")
        provider_model = self.env["l10n_pt.fiscal.provider"].__class__
        with patch.dict(
            provider_model._fields["code"]._selection, {"fake": "Fake Provider"}
        ):
            record = self.env["l10n_pt.fiscal.provider"].create(
                {"code": "fake", "name": "Fake Provider"}
            )
        invoice = self._invoice()
        invoice.journal_id.l10n_pt_doc_provider_id = record
        payment = self._payment()
        payment.invoice_ids = invoice
        payment.invalidate_recordset()
        self.assertEqual(payment._l10n_pt_fiscal_journal(), invoice.journal_id)
        self.assertEqual(payment.l10n_pt_doc_provider_id, record)

    def test_payment_with_issued_document_cannot_cancel_without_provider(self):
        """A payment carrying an issued document cannot be cancelled when
        its provider is not installed — the remote document would be
        orphaned."""
        payment = self._payment()
        payment.action_post()
        payment.l10n_pt_doc_id = "remote-doc-1"
        with self.assertRaises(UserError):
            payment.action_cancel()
        payment.invalidate_recordset()
        self.assertEqual(payment.state, "paid")

    def test_payment_receipt_report_serves_fiscal_document_pdf(self):
        """Printing the receipt of a payment with an issued fiscal
        document serves the stored fiscal PDF, not the QWeb render."""
        pdf = self._make_pdf()
        payment = self._payment()
        payment.action_post()
        attachment = self.env["ir.attachment"].create(
            {
                "name": "receipt.pdf",
                "mimetype": "application/pdf",
                "raw": pdf,
            }
        )
        self.registry._register_document(
            self._vals(
                payment,
                doc_type="RG",
                document_kind="receipt",
                pdf_attachment_id=attachment.id,
            ),
            source=payment,
        )
        content, report_type = (
            self.env["ir.actions.report"]
            .with_context(force_report_rendering=True)
            ._render_qweb_pdf("account.action_report_payment_receipt", payment.ids)
        )
        self.assertEqual(content, pdf)
        self.assertEqual(report_type, "pdf")

    def test_cancelled_payment_with_fiscal_document_cannot_be_deleted(self):
        """A cancelled payment keeps its registry rows linked, so it
        stays undeletable for the same audit-trail reason."""
        payment = self._payment()
        payment.action_post()
        self.registry._register_document(
            self._vals(payment, doc_type="RG", document_kind="receipt"),
            source=payment,
        )
        payment.action_cancel()
        with self.assertRaises(UserError):
            payment.unlink()

    def _journal_with_series(self, *doc_types):
        """Return a sale journal with a fake provider and one mirror
        series per requested doc_type; the first type mapping to each
        family slot is pinned, later ones stay unpinned."""
        provider_model = self.env["l10n_pt.fiscal.provider"].__class__
        with patch.dict(
            provider_model._fields["code"]._selection, {"fake": "Fake Provider"}
        ):
            provider = self.env["l10n_pt.fiscal.provider"].create(
                {"code": "fake", "name": "Fake Provider"}
            )
        journal = self.env["account.journal"].search([("type", "=", "sale")], limit=1)
        if not journal:
            self.skipTest("No sale journal available")
        journal.company_id.account_fiscal_country_id = self.env.ref("base.pt")
        journal.l10n_pt_doc_provider_id = provider
        Series = self.env["l10n_pt.fiscal.series"]
        pinned = set()
        for doc_type in doc_types:
            series = Series.create(
                {
                    "provider_id": provider.id,
                    "company_id": journal.company_id.id,
                    "remote_code": f"{doc_type}-series",
                    "code": f"{doc_type}2026A",
                    "doc_type": doc_type,
                    "name": f"{doc_type} series",
                }
            )
            slot = journal._l10n_pt_doc_series_fields.get(doc_type)
            if slot and slot not in pinned:
                journal[slot] = series
                pinned.add(slot)
        return journal

    def test_journal_series_slots_resolve_per_document_type(self):
        """Each journal slot serves only its own document type; an FR
        series pinned as the invoice default does not serve FT."""
        journal = self._journal_with_series("FT", "FR", "NC", "RG")
        self.assertEqual(journal.l10n_pt_doc_series_invoice_id.doc_type, "FT")
        self.assertEqual(
            journal._l10n_pt_doc_series("FT"),
            journal.l10n_pt_doc_series_invoice_id,
        )
        self.assertEqual(
            journal._l10n_pt_doc_series("NC"),
            journal.l10n_pt_doc_series_credit_note_id,
        )
        self.assertEqual(
            journal._l10n_pt_doc_series("RG"),
            journal.l10n_pt_doc_series_receipt_id,
        )
        self.assertFalse(journal._l10n_pt_doc_series("ND"))
        self.assertFalse(journal._l10n_pt_doc_series("GT"))
        fr_series = self.env["l10n_pt.fiscal.series"].search(
            [
                ("provider_id", "=", journal.l10n_pt_doc_provider_id.id),
                ("doc_type", "=", "FR"),
            ],
            limit=1,
        )
        journal.l10n_pt_doc_series_invoice_id = fr_series
        self.assertFalse(journal._l10n_pt_doc_series("FT"))
        self.assertEqual(
            journal._l10n_pt_doc_series("FR"),
            journal.l10n_pt_doc_series_invoice_id,
        )

    def _fake_provider(self):
        provider_model = self.env["l10n_pt.fiscal.provider"].__class__
        with patch.dict(
            provider_model._fields["code"]._selection, {"fake": "Fake Provider"}
        ):
            return self.env["l10n_pt.fiscal.provider"].create(
                {"code": "fake", "name": "Fake Provider"}
            )

    def _rg_series(self, provider, company, remote_code):
        return self.env["l10n_pt.fiscal.series"].create(
            {
                "provider_id": provider.id,
                "company_id": company.id,
                "remote_code": remote_code,
                "code": f"{remote_code}-code",
                "doc_type": "RG",
                "name": f"Receipt series {remote_code}",
            }
        )

    def test_payment_receipt_pin_follows_fiscal_journal(self):
        """A payment settling an invoice uses the invoice journal's
        receipt pin — receipts follow the invoice's series family; a
        standalone payment falls back to its own bank journal's."""
        provider = self._fake_provider()
        invoice = self._invoice()
        sale_journal = invoice.journal_id
        company = sale_journal.company_id
        company.account_fiscal_country_id = self.env.ref("base.pt")
        sale_journal.l10n_pt_doc_provider_id = provider
        sale_receipt = self._rg_series(provider, company, "RG-sale")
        sale_journal.l10n_pt_doc_series_receipt_id = sale_receipt

        settling = self._payment()
        settling.invoice_ids = invoice
        settling.invalidate_recordset()
        self.assertEqual(settling._l10n_pt_doc_series_for("RG"), sale_receipt)

        bank_journal = settling.journal_id
        bank_journal.company_id.account_fiscal_country_id = self.env.ref("base.pt")
        bank_journal.l10n_pt_doc_provider_id = provider
        bank_receipt = self._rg_series(provider, bank_journal.company_id, "RG-bank")
        bank_journal.l10n_pt_doc_series_receipt_id = bank_receipt

        standalone = self._payment()
        standalone.invoice_ids = False
        standalone.invalidate_recordset()
        self.assertEqual(standalone._l10n_pt_doc_series_for("RG"), bank_receipt)

    def test_series_pins_reject_wrong_journal_type(self):
        """Receipt pins belong on sales or bank journals;
        invoice-family pins on sales journals only."""
        provider = self._fake_provider()
        sale_journal = self.env["account.journal"].search(
            [("type", "=", "sale")], limit=1
        )
        bank_journal = self.env["account.journal"].search(
            [("type", "=", "bank"), ("company_id", "=", sale_journal.company_id.id)],
            limit=1,
        )
        other_journal = self.env["account.journal"].search(
            [("type", "not in", ("sale", "bank"))], limit=1
        )
        if not sale_journal or not bank_journal or not other_journal:
            self.skipTest("No sale, bank or other journal available")
        for journal in (sale_journal, bank_journal, other_journal):
            journal.company_id.account_fiscal_country_id = self.env.ref("base.pt")
            journal.l10n_pt_doc_provider_id = provider
        receipt_series = self._rg_series(provider, sale_journal.company_id, "RG-1")
        invoice_series = self.env["l10n_pt.fiscal.series"].create(
            {
                "provider_id": provider.id,
                "company_id": sale_journal.company_id.id,
                "remote_code": "FT-1",
                "code": "FT2026A",
                "doc_type": "FT",
                "name": "Invoice series",
            }
        )
        # Receipts are allowed on both sales and bank journals.
        sale_journal.l10n_pt_doc_series_receipt_id = receipt_series
        bank_journal.l10n_pt_doc_series_receipt_id = receipt_series
        with self.assertRaises(UserError):
            other_journal.l10n_pt_doc_series_receipt_id = receipt_series
        with self.assertRaises(UserError):
            bank_journal.l10n_pt_doc_series_invoice_id = invoice_series
