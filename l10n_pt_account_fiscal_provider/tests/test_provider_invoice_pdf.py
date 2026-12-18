# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from contextlib import ExitStack, contextmanager
from io import BytesIO
from unittest.mock import Mock, patch

from odoo.exceptions import UserError
from odoo.tests import common
from odoo.tools.pdf import PdfFileWriter

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@common.tagged("post_install", "-at_install")
class TestProviderInvoicePdf(AccountTestInvoicingCommon):
    """Provider-backed moves only ever use the provider's official PDF."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provider_code = "test_provider"

    def setUp(self):
        super().setUp()
        # Invoice reports render in the customer partner's language;
        # pin it so the translated uncertified marker stays assertable
        # on databases whose partner lang default is not English.
        self.partner_a.lang = "en_US"
        # The PDF retry budget is real in production but must not slow
        # tests down.
        self.env = self.env(context=dict(self.env.context, l10n_pt_pdf_retry_delay=0))

    def test_direct_print_returns_provider_pdf(self):
        """Print on an issued provider invoice returns the provider PDF."""
        pdf = self._make_pdf()
        with self._issued_invoice(pdf=pdf) as (invoice, stub):
            report = self.env["ir.actions.report"].with_context(
                force_report_rendering=True
            )
            content, report_type = report._render_qweb_pdf(
                "account.account_invoices", invoice.ids
            )
            self.assertEqual(content, pdf)
            self.assertEqual(report_type, "pdf")
            invoice.invalidate_recordset()
            self.assertEqual(bytes(invoice.invoice_pdf_report_id.raw), pdf)
            # The certified PDF is pinned as the main attachment, so the
            # chatter preview shows it instead of staying invisible.
            self.assertEqual(
                invoice.message_main_attachment_id, invoice.invoice_pdf_report_id
            )
            # Printing again reuses the stored official document.
            content, _ = report._render_qweb_pdf(
                "account.account_invoices", invoice.ids
            )
            self.assertEqual(content, pdf)
        self.assertEqual(stub._get_fiscal_document_pdf.call_count, 1)

    def test_direct_print_credit_note_returns_provider_pdf(self):
        """Print on an issued provider credit note returns the provider PDF."""
        pdf = self._make_pdf()
        with self._issued_invoice(pdf=pdf, move_type="out_refund") as (
            invoice,
            stub,
        ):
            content, report_type = (
                self.env["ir.actions.report"]
                .with_context(force_report_rendering=True)
                ._render_qweb_pdf("account.account_invoices", invoice.ids)
            )
            self.assertEqual(content, pdf)
            self.assertEqual(report_type, "pdf")
        stub._get_fiscal_document_pdf.assert_called_once()

    def test_send_blocked_when_provider_pdf_unavailable(self):
        """Send & Print reports a retryable error instead of any PDF."""
        with self._issued_invoice(pdf=None) as (invoice, stub):
            confirm_calls = stub._get_fiscal_document_pdf.call_count
            message_count = len(invoice.message_ids)
            attachments = self.env["account.move.send"]._generate_and_send_invoices(
                invoice, allow_fallback_pdf=True
            )
            invoice.invalidate_recordset()
            self.assertFalse(attachments)
            self.assertFalse(invoice.invoice_pdf_report_id)
            self.assertFalse(invoice.invoice_pdf_report_file)
            self.assertFalse(invoice.message_main_attachment_id)
            self.assertGreater(len(invoice.message_ids), message_count)
            # Send added no fetch attempts beyond the Confirm-time sync.
            self.assertEqual(stub._get_fiscal_document_pdf.call_count, confirm_calls)

    def test_send_reports_error_when_provider_pdf_unavailable(self):
        """Without a stored PDF, Send reports a retryable error and sends
        nothing — provider moves never fall back to a local render."""
        with self._issued_invoice(pdf=None) as (invoice, stub):
            confirm_calls = stub._get_fiscal_document_pdf.call_count
            invoice.partner_id.email = "customer@example.com"
            attachments = self.env["account.move.send"]._generate_and_send_invoices(
                invoice, allow_fallback_pdf=True, sending_methods=["email"]
            )
            invoice.invalidate_recordset()
            self.assertFalse(attachments)
            self.assertFalse(invoice.invoice_pdf_report_id)
            self.assertFalse(invoice.invoice_pdf_report_file)
            self.assertTrue(
                invoice.message_ids.filtered(
                    lambda message: "legal document" in str(message.body).lower()
                )
            )
            self.assertFalse(
                self.env["mail.mail"].search(
                    [("recipient_ids", "in", invoice.partner_id.ids)]
                )
            )
            # Send added no fetch attempts beyond the Confirm-time sync.
            self.assertEqual(stub._get_fiscal_document_pdf.call_count, confirm_calls)
            # Print degrades to a marked uncertified copy.
            invoice.invalidate_recordset()
            self.assertTrue(invoice.l10n_pt_pdf_uncertified)
            html = self.env["ir.actions.report"]._render_qweb_html(
                "account.account_invoices", invoice.ids
            )[0]
            self.assertIn(b"NON-CERTIFIED", html)

    def test_send_raises_when_provider_pdf_unavailable_without_fallback(self):
        """Without fallback, the same situation surfaces as a UserError."""
        with (
            self._issued_invoice(pdf=None) as (invoice, _stub),
            self.assertRaises(UserError),
        ):
            self.env["account.move.send"]._generate_and_send_invoices(
                invoice, allow_fallback_pdf=False
            )

    def test_unissued_provider_move_renders_uncertified_copy(self):
        """A provider move that was never issued renders a marked
        uncertified copy instead of a fiscal document."""
        with self._issued_invoice(pdf=self._make_pdf(), doc_id=None) as (
            invoice,
            stub,
        ):
            invoice.invalidate_recordset()
            self.assertTrue(invoice.l10n_pt_pdf_uncertified)
            self.assertFalse(invoice.invoice_pdf_report_id)
            html = self.env["ir.actions.report"]._render_qweb_html(
                "account.account_invoices", invoice.ids
            )[0]
            self.assertIn(b"NON-CERTIFIED", html)
        stub._get_fiscal_document_pdf.assert_not_called()
        stub._create_fiscal_document.assert_not_called()

    def test_print_falls_back_to_uncertified_copy(self):
        """Print renders a marked uncertified copy when the provider
        PDF cannot be retrieved."""
        with self._issued_invoice(pdf=None) as (invoice, _stub):
            self.env["l10n_pt.fiscal.document"]._register_document(
                {
                    "provider": self.provider_code,
                    "company_id": invoice.company_id.id,
                    "doc_type": "FT",
                    "document_kind": "invoice",
                    "remote_id": invoice.l10n_pt_doc_id,
                    "preview_url": "https://provider.example/doc/1",
                },
                source=invoice,
            )
            action = invoice.action_print_pdf()
            self.assertNotIn("provider.example", str(action))
            invoice.invalidate_recordset()
            self.assertTrue(invoice.l10n_pt_pdf_uncertified)
            html = self.env["ir.actions.report"]._render_qweb_html(
                "account.account_invoices", invoice.ids
            )[0]
            self.assertIn(b"NON-CERTIFIED", html)

    def test_send_uses_provider_pdf_not_local(self):
        """Send & Print sends the provider PDF, never a local copy."""
        pdf = self._make_pdf()
        with self._issued_invoice(pdf=pdf) as (invoice, stub):
            attachments = self.env["account.move.send"]._generate_and_send_invoices(
                invoice, allow_fallback_pdf=True
            )
            invoice.invalidate_recordset()
            self.assertTrue(attachments)
            self.assertEqual(bytes(invoice.invoice_pdf_report_id.raw), pdf)
            self.assertTrue(any(bytes(a.raw) == pdf for a in attachments))
            stub._get_fiscal_document_pdf.assert_called()

    def test_cancel_voids_provider_document(self):
        """Cancelling an issued invoice voids the provider document."""
        with self._issued_invoice(pdf=self._make_pdf()) as (invoice, stub):
            invoice.button_cancel()
            invoice.invalidate_recordset()
            self.assertEqual(invoice.state, "cancel")
            stub._cancel_fiscal_document.assert_called_once()
            # A cancelled move can never be reconfirmed.
            with self.assertRaises(UserError):
                invoice.button_draft()

    def test_cancel_blocked_when_provider_refuses(self):
        """A provider that cannot void documents blocks the local cancel."""
        with self._issued_invoice(pdf=self._make_pdf()) as (invoice, stub):
            stub._cancel_fiscal_document.side_effect = UserError("cannot void")
            with self.assertRaises(UserError):
                invoice.button_cancel()
            invoice.invalidate_recordset()
            self.assertEqual(invoice.state, "posted")

    def test_post_keeps_issuance_when_provider_pdf_unavailable(self):
        """Issuance succeeds even when the provider has no PDF yet."""
        stub = self._provider_stub(None)

        def _create_fiscal_document(move):
            move.write(
                {
                    "l10n_pt_doc_id": "remote-id",
                    "l10n_pt_doc_number": "FT A/1",
                }
            )

        stub._create_fiscal_document.side_effect = _create_fiscal_document
        with self._provider_patch(stub) as record:
            journal = self.company_data["default_journal_sale"]
            journal.company_id.account_fiscal_country_id = self.env.ref("base.pt")
            journal.write({"l10n_pt_doc_provider_id": record.id})
            invoice = self.init_invoice(
                "out_invoice", amounts=[1000], post=False, journal=journal
            )
            invoice.action_post()
            invoice.invalidate_recordset()
            self.assertEqual(invoice.state, "posted")
            self.assertEqual(invoice.l10n_pt_doc_id, "remote-id")
            self.assertFalse(invoice.invoice_pdf_report_id)
            self.assertFalse(invoice.invoice_pdf_report_file)
        stub._create_fiscal_document.assert_called_once()
        stub._get_fiscal_document_pdf.assert_called()

    def test_post_batch_rolls_back_when_one_provider_call_fails(self):
        """A provider failure on one move rolls back the whole posting batch."""
        journal = self.company_data["default_journal_sale"]
        stub = self._provider_stub(self._make_pdf())
        calls = []

        def _create_fiscal_document(move):
            calls.append(move.id)
            if len(calls) == 2:
                raise UserError(self.env._("provider rejected the document"))
            move.write(
                {
                    "l10n_pt_doc_id": f"remote-{move.id}",
                    "l10n_pt_doc_number": "FT A/1",
                }
            )

        stub._create_fiscal_document.side_effect = _create_fiscal_document
        journal.company_id.account_fiscal_country_id = self.env.ref("base.pt")
        with self._provider_patch(stub) as record:
            journal.write({"l10n_pt_doc_provider_id": record.id})
            first = self.init_invoice(
                "out_invoice", amounts=[1000], post=False, journal=journal
            )
            second = self.init_invoice(
                "out_invoice", amounts=[1000], post=False, journal=journal
            )
            with self.assertRaises(UserError):
                (first | second).action_post()
            first.invalidate_recordset()
            second.invalidate_recordset()
            self.assertEqual(first.state, "draft")
            self.assertEqual(second.state, "draft")
            self.assertFalse(first.l10n_pt_doc_id)
            self.assertFalse(second.l10n_pt_doc_id)
        self.assertEqual(len(calls), 2)

    def test_pt_invoice_without_provider_uses_proforma_title(self):
        """A posted PT customer invoice with no provider renders proforma."""
        invoice = self.init_invoice("out_invoice", amounts=[1000], post=True)
        pt = self.env.ref("base.pt")
        invoice.company_id.write(
            {"country_id": pt.id, "account_fiscal_country_id": pt.id}
        )
        invoice.invalidate_recordset()
        self.assertEqual(invoice.country_code, "PT")
        self.assertFalse(invoice.l10n_pt_doc_provider_id)
        self.assertFalse(invoice.l10n_pt_doc_id)
        html = self.env["ir.actions.report"]._render_qweb_html(
            "account.account_invoices", invoice.ids
        )[0]
        self.assertIn(b"Proforma Invoice", html)

    def test_native_title_kept_for_non_qualifying_invoices(self):
        """Non-PT, draft, credit note and provider moves are not proforma."""
        report = self.env["ir.actions.report"]
        invoice = self.init_invoice("out_invoice", amounts=[1000], post=True)
        html = report._render_qweb_html("account.account_invoices", invoice.ids)[0]
        self.assertNotIn(b"Proforma Invoice", html)

        pt = self.env.ref("base.pt")
        invoice.company_id.write(
            {"country_id": pt.id, "account_fiscal_country_id": pt.id}
        )

        draft = self.init_invoice("out_invoice", amounts=[1000], post=False)
        html = report._render_qweb_html("account.account_invoices", draft.ids)[0]
        self.assertNotIn(b"Proforma Invoice", html)

        refund = self.init_invoice("out_refund", amounts=[1000], post=True)
        html = report._render_qweb_html("account.account_invoices", refund.ids)[0]
        self.assertNotIn(b"Proforma Invoice", html)

        pdf = self._make_pdf()
        with self._issued_invoice(pdf=pdf) as (provider_invoice, _stub):
            html = report._render_qweb_html(
                "account.account_invoices", provider_invoice.ids
            )[0]
            self.assertNotIn(b"Proforma Invoice", html)

    def test_journal_provider_change_keeps_posted_document(self):
        """Journal edits refresh unissued drafts; issued docs keep their values."""
        pdf = self._make_pdf()
        journal = self.company_data["default_journal_sale"]
        stub = self._provider_stub(pdf)

        def _create_fiscal_document(move):
            move.write(
                {
                    "l10n_pt_doc_id": "remote-id",
                    "l10n_pt_doc_number": "FT A/1",
                }
            )

        stub._create_fiscal_document.side_effect = _create_fiscal_document
        with self._provider_patch(stub) as record:
            old_draft = self.init_invoice(
                "out_invoice", amounts=[1000], post=False, journal=journal
            )
            posted_plain = self.init_invoice(
                "out_invoice", amounts=[1000], post=True, journal=journal
            )
            self.assertFalse(old_draft.l10n_pt_doc_provider_id)
            self.assertFalse(old_draft.l10n_pt_doc_type)
            self.assertFalse(posted_plain.l10n_pt_doc_provider_id)
            journal.company_id.account_fiscal_country_id = self.env.ref("base.pt")
            journal.write({"l10n_pt_doc_provider_id": record.id})
            self.assertEqual(old_draft.l10n_pt_doc_provider_id, record)
            self.assertEqual(old_draft.l10n_pt_doc_type, "FT")
            self.assertFalse(posted_plain.l10n_pt_doc_provider_id)
            new_draft = self.init_invoice(
                "out_invoice", amounts=[1000], post=False, journal=journal
            )
            self.assertEqual(new_draft.l10n_pt_doc_provider_id, record)
            self.assertEqual(new_draft.l10n_pt_doc_type, "FT")
            new_draft.action_post()
            self.assertEqual(new_draft.l10n_pt_doc_provider_id, record)
            self.assertEqual(new_draft.l10n_pt_doc_type, "FT")
            journal.write({"l10n_pt_doc_provider_id": False})
            old_draft.invalidate_recordset()
            new_draft.invalidate_recordset()
            posted_plain.invalidate_recordset()
            self.assertFalse(old_draft.l10n_pt_doc_provider_id)
            self.assertFalse(old_draft.l10n_pt_doc_type)
            self.assertFalse(posted_plain.l10n_pt_doc_provider_id)
            self.assertEqual(new_draft.l10n_pt_doc_provider_id, record)
            self.assertEqual(new_draft.l10n_pt_doc_type, "FT")
            content, _ = (
                self.env["ir.actions.report"]
                .with_context(force_report_rendering=True)
                ._render_qweb_pdf("account.account_invoices", new_draft.ids)
            )
            self.assertEqual(content, pdf)
        stub._get_fiscal_document_pdf.assert_called_once()

    def test_post_blocked_when_provider_differs_from_journal(self):
        """Posting requires the stored provider to match the journal's."""
        journal = self.company_data["default_journal_sale"]
        journal.company_id.account_fiscal_country_id = self.env.ref("base.pt")
        stub = self._provider_stub(self._make_pdf())

        def _create_fiscal_document(move):
            move.write(
                {
                    "l10n_pt_doc_id": "remote-id",
                    "l10n_pt_doc_number": "FT A/1",
                }
            )

        stub._create_fiscal_document.side_effect = _create_fiscal_document
        expected = (
            r"The legal document provider on .+ does not match "
            r"the provider configured on journal .+\."
        )
        with self._provider_patch(stub) as record:
            # Stored provider set while the journal has none.
            invoice = self.init_invoice(
                "out_invoice", amounts=[1000], post=False, journal=journal
            )
            invoice.l10n_pt_doc_provider_id = record
            with (
                self.assertRaisesRegex(UserError, expected),
                self.env.cr.savepoint(),
            ):
                invoice.action_post()
            invoice.invalidate_recordset()
            self.assertEqual(invoice.state, "draft")
            stub._create_fiscal_document.assert_not_called()

            # Journal provider set, then the draft's provider cleared.
            journal.write({"l10n_pt_doc_provider_id": record.id})
            cleared = self.init_invoice(
                "out_invoice", amounts=[1000], post=False, journal=journal
            )
            self.assertEqual(cleared.l10n_pt_doc_provider_id, record)
            cleared.l10n_pt_doc_provider_id = False
            with (
                self.assertRaisesRegex(UserError, expected),
                self.env.cr.savepoint(),
            ):
                cleared.action_post()
            cleared.invalidate_recordset()
            self.assertEqual(cleared.state, "draft")
        stub._create_fiscal_document.assert_not_called()

    def test_uninstalled_adapter_keeps_cached_pdf(self):
        """Issued documents keep cached PDFs after the adapter is removed."""
        pdf = self._make_pdf()
        stub = self._provider_stub(pdf)
        with self._provider_patch(stub) as record:
            cached_invoice = self.init_invoice("out_invoice", amounts=[1000], post=True)
            cached_invoice.write(
                {
                    "l10n_pt_doc_provider_id": record.id,
                    "l10n_pt_doc_id": "remote-id",
                }
            )
            uncached_invoice = self.init_invoice(
                "out_invoice", amounts=[1000], post=True
            )
            uncached_invoice.write(
                {
                    "l10n_pt_doc_provider_id": record.id,
                    "l10n_pt_doc_id": "remote-id-2",
                }
            )
            # Only the cached invoice got its PDF fetched at issuance.
            cached_invoice._l10n_pt_ensure_document_pdf()
            content, _ = (
                self.env["ir.actions.report"]
                .with_context(force_report_rendering=True)
                ._render_qweb_pdf("account.account_invoices", cached_invoice.ids)
            )
            self.assertEqual(content, pdf)
        # The adapter implementation is gone; uninstalling it archives
        # the registration row through the selection ondelete policy.
        for invoice in (cached_invoice, uncached_invoice):
            invoice.invalidate_recordset()
        record.invalidate_recordset()
        self.assertTrue(record.exists())
        self.assertEqual(cached_invoice.l10n_pt_doc_provider_id, record)
        record.write({"active": False})
        record.invalidate_recordset()
        self.assertFalse(record.active)
        # The cached PDF still prints without the adapter.
        content, _ = (
            self.env["ir.actions.report"]
            .with_context(force_report_rendering=True)
            ._render_qweb_pdf("account.account_invoices", cached_invoice.ids)
        )
        self.assertEqual(content, pdf)
        # Without a stored PDF, printing renders a marked uncertified copy.
        uncached_invoice.invalidate_recordset()
        self.assertTrue(uncached_invoice.l10n_pt_pdf_uncertified)
        html = self.env["ir.actions.report"]._render_qweb_html(
            "account.account_invoices", uncached_invoice.ids
        )[0]
        self.assertIn(b"NON-CERTIFIED", html)
        # Re-registering resolves to the same durable record.
        with self._provider_patch(stub):
            self.assertEqual(
                self.env["l10n_pt.fiscal.provider"]
                ._register_provider(self.provider_code)
                .id,
                record.id,
            )
        self.assertTrue(record.active)

    def test_legal_documents_use_provider_pdf(self):
        """Portal and direct download return the provider PDF, not a stale copy."""
        pdf = self._make_pdf()
        with self._issued_invoice(pdf=pdf) as (invoice, stub):
            documents = invoice._get_invoice_legal_documents_all(allow_fallback=True)
            self.assertEqual(
                [bytes(document["content"]) for document in documents], [pdf]
            )
            document = invoice._get_invoice_legal_documents("pdf", allow_fallback=True)
            self.assertEqual(len(document), 1)
            self.assertEqual(bytes(document[0]["content"]), pdf)
        stub._get_fiscal_document_pdf.assert_called_once()

    def test_legal_documents_error_when_provider_pdf_unavailable(self):
        """Download paths surface the retryable error instead of a stale PDF."""
        with self._issued_invoice(pdf=None) as (invoice, stub):
            confirm_calls = stub._get_fiscal_document_pdf.call_count
            for call in (
                lambda: invoice._get_invoice_legal_documents_all(allow_fallback=True),
                lambda: invoice._get_invoice_legal_documents(
                    "pdf", allow_fallback=True
                ),
            ):
                with self.assertRaises(UserError) as error:
                    call()
                self.assertIn("has not been retrieved", str(error.exception))
        # The download attempts added no fetch calls beyond the
        # Confirm-time sync.
        self.assertEqual(stub._get_fiscal_document_pdf.call_count, confirm_calls)

    def test_payment_repost_issues_new_document_after_draft_reset(self):
        """Resetting a paid payment to draft voids its document and
        clears the identity; reposting issues a fresh one."""
        journal = self.env["account.journal"].search(
            [("type", "=", "bank"), ("company_id", "=", self.env.company.id)],
            limit=1,
        )
        if not journal:
            self.skipTest("No bank journal available")
        stub = self._provider_stub(self._make_pdf())
        calls = []

        def _create_fiscal_document(payment):
            calls.append(payment.id)
            payment.write(
                {
                    "l10n_pt_doc_id": f"remote-{len(calls)}",
                    "l10n_pt_doc_number": f"RG {len(calls)}",
                }
            )

        stub._create_fiscal_document.side_effect = _create_fiscal_document
        with self._provider_patch(stub) as record:
            journal.company_id.account_fiscal_country_id = self.env.ref("base.pt")
            journal.l10n_pt_doc_provider_id = record
            payment = self.env["account.payment"].create(
                {
                    "payment_type": "inbound",
                    "partner_type": "customer",
                    "amount": 10,
                    "journal_id": journal.id,
                    "partner_id": self.partner_a.id,
                }
            )
            payment.action_post()
            payment.invalidate_recordset()
            self.assertEqual(payment.l10n_pt_doc_id, "remote-1")
            payment.action_draft()
            payment.invalidate_recordset()
            self.assertEqual(payment.state, "draft")
            self.assertFalse(payment.l10n_pt_doc_id)
            stub._cancel_fiscal_document.assert_called_once()
            payment.action_post()
            payment.invalidate_recordset()
            self.assertEqual(payment.l10n_pt_doc_id, "remote-2")
        self.assertEqual(len(calls), 2)

    def _receipt_payment(self, journal, record):
        """Create and post an inbound payment on the fiscal journal."""
        journal.company_id.account_fiscal_country_id = self.env.ref("base.pt")
        journal.l10n_pt_doc_provider_id = record
        payment = self.env["account.payment"].create(
            {
                "payment_type": "inbound",
                "partner_type": "customer",
                "amount": 10,
                "journal_id": journal.id,
                "partner_id": self.partner_a.id,
            }
        )
        payment.action_post()
        payment.invalidate_recordset()
        return payment

    def test_manual_receipt_policy_requires_issue_before_print(self):
        """Manual receipt policy: posting does not issue, printing is
        blocked until the Issue Receipt button is used."""
        journal = self.env["account.journal"].search(
            [("type", "=", "bank"), ("company_id", "=", self.env.company.id)],
            limit=1,
        )
        if not journal:
            self.skipTest("No bank journal available")
        stub = self._provider_stub(self._make_pdf())

        def _create_fiscal_document(payment):
            payment.write({"l10n_pt_doc_id": "remote-rg", "l10n_pt_doc_number": "RG 1"})

        stub._create_fiscal_document.side_effect = _create_fiscal_document
        with self._provider_patch(stub) as record:
            record.receipt_policy = "manual"
            payment = self._receipt_payment(journal, record)
            self.assertFalse(payment.l10n_pt_doc_id)
            stub._create_fiscal_document.assert_not_called()

            with self.assertRaisesRegex(UserError, "Issue Receipt"):
                payment.action_l10n_pt_print_pdf()

            payment.action_l10n_pt_issue_receipt()
            payment.invalidate_recordset()
            self.assertTrue(payment.l10n_pt_doc_id)

            action = payment.action_l10n_pt_print_pdf()
            self.assertEqual(action["type"], "ir.actions.act_url")

    def test_on_print_receipt_policy_issues_at_print_time(self):
        """On Print receipt policy: posting does not issue; printing
        issues the receipt best-effort in the same go."""
        journal = self.env["account.journal"].search(
            [("type", "=", "bank"), ("company_id", "=", self.env.company.id)],
            limit=1,
        )
        if not journal:
            self.skipTest("No bank journal available")
        stub = self._provider_stub(self._make_pdf())

        def _create_fiscal_document(payment):
            payment.write(
                {"l10n_pt_doc_id": "remote-rg2", "l10n_pt_doc_number": "RG 2"}
            )

        stub._create_fiscal_document.side_effect = _create_fiscal_document
        with self._provider_patch(stub) as record:
            record.receipt_policy = "on_print"
            payment = self._receipt_payment(journal, record)
            self.assertFalse(payment.l10n_pt_doc_id)

            payment.action_l10n_pt_print_pdf()
            payment.invalidate_recordset()
            self.assertTrue(payment.l10n_pt_doc_id)

    def _make_pdf(self):
        """Return the bytes of a valid one-page blank PDF."""
        buffer = BytesIO()
        writer = PdfFileWriter()
        writer.add_blank_page(200, 200)
        writer.write(buffer)
        return buffer.getvalue()

    def _provider_stub(self, pdf):
        """Return a stub implementing the provider contract under test."""
        stub = Mock()
        stub._description = "Test Provider"
        stub._is_available.return_value = True
        stub._get_document_type.return_value = "FT"
        stub._get_fiscal_document_pdf.return_value = pdf
        # Series support is opt-in per test; the default stub does not
        # require a Document Series pick on confirm.
        stub._supports_document_series.return_value = False
        return stub

    @contextmanager
    def _provider_patch(self, stub):
        """Resolve ``test_provider`` to ``stub`` and yield its record."""
        provider_model = self.env["l10n_pt.fiscal.provider"].__class__
        contract_methods = (
            "_is_available",
            "_get_document_type",
            "_create_fiscal_document",
            "_cancel_fiscal_document",
            "_get_fiscal_document_pdf",
            "_supports_document_series",
            "_sync_document_series",
        )
        patches = [
            patch.object(
                provider_model, "_provider_codes", return_value=[self.provider_code]
            ),
            # Selection fields validate writes against ``_selection``;
            # registering a fake code needs it whitelisted for the test.
            patch.dict(
                provider_model._fields["code"]._selection,
                {self.provider_code: "Test Provider"},
            ),
        ]
        patches += [
            patch.object(
                provider_model,
                method,
                lambda self_, *args, _method=method, **kwargs: getattr(stub, _method)(
                    *args, **kwargs
                ),
            )
            for method in contract_methods
        ]
        with ExitStack() as stack:
            for patcher in patches:
                stack.enter_context(patcher)
            record = self.env["l10n_pt.fiscal.provider"]._register_provider(
                self.provider_code
            )
            yield record

    @contextmanager
    def _issued_invoice(self, pdf=None, doc_id="remote-id", move_type="out_invoice"):
        """Yield ``(invoice, stub)`` for a posted move on the stub provider."""
        invoice = self.init_invoice(move_type, amounts=[1000], post=True)
        stub = self._provider_stub(pdf)
        with self._provider_patch(stub) as record:
            vals = {"l10n_pt_doc_provider_id": record.id}
            if doc_id is not None:
                vals["l10n_pt_doc_id"] = doc_id
            invoice.write(vals)
            # Simulate the Confirm-time best-effort PDF fetch.
            invoice._l10n_pt_sync_document_pdf()
            yield invoice, stub
