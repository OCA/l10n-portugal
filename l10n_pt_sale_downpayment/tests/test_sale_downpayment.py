# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import common, tagged
from odoo.tools import format_amount


@tagged("-at_install", "post_install")
class TestSaleDownpayment(common.TransactionCase):
    """Applied down payments are moved off the final invoice into a
    credit note. The credit note must be a proper refund document:
    a negative line copied verbatim would keep an out_invoice with
    negative quantities, which fiscal providers reject."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Downpayment accounting is provider-independent. Databases with a
        # fiscal provider configured must not send these test invoices to
        # the external provider.
        if "l10n_pt_doc_provider_id" in cls.env["account.journal"]._fields:
            cls.env["account.journal"].search(
                [("type", "=", "sale"), ("company_id", "=", cls.env.company.id)]
            ).l10n_pt_doc_provider_id = False
        cls.partner = cls.env["res.partner"].create(
            {"name": "Customer", "email": "customer@example.com", "lang": "en_US"}
        )
        cls.product = cls.env["product.product"].create(
            {"name": "Product", "list_price": 100.0, "invoice_policy": "order"}
        )

    def _create_order_with_downpayment(self):
        order = self.env["sale.order"].create(
            {
                "partner_id": self.partner.id,
                "order_line": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 2,
                            "price_unit": 100.0,
                        }
                    )
                ],
            }
        )
        order.action_confirm()
        downpayment_invoice = self._create_downpayment(order, 50)
        return order, downpayment_invoice

    def _create_downpayment(self, order, amount):
        wizard = self.env["sale.advance.payment.inv"].create(
            {
                "sale_order_ids": [Command.set(order.ids)],
                "advance_payment_method": "percentage",
                "amount": amount,
            }
        )
        downpayment_invoice = wizard._create_invoices(order)
        downpayment_invoice.action_post()
        return downpayment_invoice

    def test_applied_downpayment_generates_credit_note(self):
        order, downpayment_invoice = self._create_order_with_downpayment()

        (invoice,) = order._create_invoices(final=True)

        # The final invoice carries no applied down payment lines.
        self.assertFalse(
            invoice.invoice_line_ids.filtered(
                lambda line: line.is_downpayment and line.price_subtotal < 0
            )
        )

        # The down payment is credited by a dedicated credit note that
        # reverses the down payment invoice with positive line values.
        (credit_note,) = downpayment_invoice.reversal_move_ids
        self.assertEqual(credit_note.move_type, "out_refund")
        self.assertEqual(credit_note.reversed_entry_id, downpayment_invoice)
        self.assertEqual(credit_note.l10n_pt_advance_payment_invoice_id, invoice)
        credit_lines = credit_note.invoice_line_ids.filtered("is_downpayment")
        self.assertTrue(credit_lines)
        for line in credit_lines:
            self.assertGreater(line.quantity, 0)
            self.assertGreater(line.price_unit, 0)
        self.assertAlmostEqual(
            credit_note.amount_total, downpayment_invoice.amount_total, places=2
        )

        # The Down Payments section stays, but no customer-facing note is
        # needed while the credit note has not been issued.
        downpayment_sections = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "line_section"
        )
        self.assertEqual(len(downpayment_sections), 1)
        self.assertFalse(
            invoice.invoice_line_ids.filtered(
                lambda line: line.display_type == "line_note"
            )
        )

        # Once issued, the customer-facing note explicitly identifies the
        # credit note applying the advance payment, the credited advance
        # invoice, and the open amount.
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        invoice.action_post()
        (note,) = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "line_note"
        )
        self.assertIn("credit note", note.name.lower())
        self.assertIn(credit_note.name, note.name)
        self.assertIn(downpayment_invoice.name, note.name)
        open_amount = invoice.amount_total - credit_note.amount_total
        self.assertIn(
            format_amount(self.env, open_amount, invoice.currency_id), note.name
        )

    def test_confirm_credit_notes_on_invoice_posting(self):
        order, downpayment_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)
        credit_note = downpayment_invoice.reversal_move_ids

        # Validating the invoice asks to confirm the credit notes instead
        # of posting right away.
        action = invoice.action_post()
        self.assertEqual(action["res_model"], "l10n.pt.advance.payment.confirm")
        self.assertEqual(invoice.state, "draft")

        # Confirming posts the credit notes along with the invoice.
        wizard = self.env["l10n.pt.advance.payment.confirm"].browse(action["res_id"])
        wizard.action_confirm()
        self.assertEqual(credit_note.state, "posted")
        self.assertEqual(invoice.state, "posted")

    def test_banner_confirm_posts_credit_notes(self):
        order, downpayment_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)
        credit_note = downpayment_invoice.reversal_move_ids

        # The invoice banner offers a quick action to confirm the
        # credit notes without posting the invoice.
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()

        self.assertEqual(credit_note.state, "posted")
        self.assertEqual(invoice.state, "draft")

    def test_reposting_reset_invoice_does_not_duplicate_advance_note(self):
        """Revalidating a reset invoice reuses its advance payment note."""
        order, _downpayment_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        invoice.action_post()
        (note,) = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "line_note"
        )

        invoice.button_draft()
        invoice.action_post()

        self.assertEqual(
            invoice.invoice_line_ids.filtered(
                lambda line: line.display_type == "line_note"
            ),
            note,
        )

    def test_linked_credit_note_is_protected_until_invoice_is_cancelled(self):
        """An active final invoice protects the credit applying its advance."""
        order, downpayment_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)
        credit_note = downpayment_invoice.reversal_move_ids
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        self.assertEqual(credit_note.state, "posted")

        with self.assertRaisesRegex(UserError, "cannot be cancelled"):
            credit_note.button_cancel()
        self.assertEqual(credit_note.state, "posted")

        invoice.button_cancel()
        credit_note.button_cancel()
        self.assertEqual(credit_note.state, "cancel")

    def test_linked_credit_note_cannot_be_deleted(self):
        """An active final invoice protects its advance credit from deletion."""
        order, downpayment_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)
        credit_note = downpayment_invoice.reversal_move_ids
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        self.assertEqual(invoice.state, "draft")
        self.assertEqual(credit_note.state, "posted")

        with self.assertRaisesRegex(UserError, "cannot be deleted"):
            credit_note.unlink()

        self.assertTrue(credit_note.exists())

    def test_cancelled_credit_note_blocks_invoice_validation(self):
        """An invoice cannot be validated with a cancelled advance credit."""
        order, downpayment_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)
        credit_note = downpayment_invoice.reversal_move_ids
        credit_note.write({"state": "cancel"})

        with self.assertRaisesRegex(UserError, "cancelled"):
            invoice.action_post()

        self.assertEqual(invoice.state, "draft")

    def test_advance_note_uses_customer_language(self):
        """The customer reads the advance explanation in their own language."""
        self.env["res.lang"]._activate_and_install_lang("pt_PT")
        self.env.user.lang = "en_US"
        self.partner.lang = "pt_PT"
        order, _downpayment_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)

        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        invoice.action_post()

        (note,) = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "line_note"
        )
        self.assertIn("nota de crédito", note.name)

    def test_credit_note_reconciles_final_invoice_not_unpaid_advance(self):
        """An unpaid advance stays open; its credit note pays the final invoice."""
        order, downpayment_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)
        credit_note = downpayment_invoice.reversal_move_ids

        # Confirming the credit note assigns its credit to the final
        # invoice, even though that invoice is still a draft.
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        invoice.action_post()

        # The advance invoice remains open: it is still the customer's
        # debt for the advance. The credit note covers the same amount
        # on the final invoice, so the two open residuals add up to the
        # order total rather than charging the advance twice.
        self.assertEqual(downpayment_invoice.payment_state, "not_paid")
        self.assertEqual(credit_note.amount_residual, 0)
        self.assertAlmostEqual(
            invoice.amount_residual,
            invoice.amount_total - credit_note.amount_total,
            places=2,
        )
        self.assertAlmostEqual(
            downpayment_invoice.amount_residual + invoice.amount_residual,
            invoice.amount_total,
            places=2,
        )

    def test_partially_paid_downpayment_credit_applies_to_final_invoice(self):
        """A partial advance payment stays due; the full credit pays the invoice."""
        order, downpayment_invoice = self._create_order_with_downpayment()
        partial_amount = downpayment_invoice.amount_total / 2
        (
            self.env["account.payment.register"]
            .with_context(
                active_model="account.move", active_ids=downpayment_invoice.ids
            )
            .create({"amount": partial_amount})
            ._create_payments()
        )
        self.assertEqual(downpayment_invoice.payment_state, "partial")
        (invoice,) = order._create_invoices(final=True)
        credit_note = downpayment_invoice.reversal_move_ids

        # The payment made on the advance invoice is preserved. Only the
        # automatic reversal reconciliation is moved to the final invoice.
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        invoice.action_post()

        self.assertEqual(downpayment_invoice.payment_state, "partial")
        self.assertAlmostEqual(
            downpayment_invoice.amount_residual,
            downpayment_invoice.amount_total - partial_amount,
            places=2,
        )
        self.assertEqual(credit_note.amount_residual, 0)
        self.assertAlmostEqual(
            invoice.amount_residual,
            invoice.amount_total - credit_note.amount_total,
            places=2,
        )

    def test_final_invoice_email_includes_credit_note_pdf(self):
        """The final invoice email delivers the invoice and its advance credit."""
        order, downpayment_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)
        credit_note = downpayment_invoice.reversal_move_ids
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        invoice.action_post()

        wizard = (
            self.env["account.move.send.wizard"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"sending_methods": ["email"]})
        )
        credit_note_filename = credit_note._get_invoice_report_filename(
            report=wizard.pdf_report_id
        )
        self.assertIn(
            credit_note_filename,
            [attachment["name"] for attachment in wizard.mail_attachments_widget],
        )

        wizard.action_send_and_print()

        message = self.env["mail.message"].search(
            [("model", "=", "account.move"), ("res_id", "=", invoice.id)],
            order="id desc",
            limit=1,
        )
        self.assertTrue(credit_note.invoice_pdf_report_id)
        attachments = {
            attachment.name: attachment.checksum
            for attachment in message.attachment_ids
        }
        self.assertEqual(
            attachments.get(invoice.invoice_pdf_report_id.name),
            invoice.invoice_pdf_report_id.checksum,
        )
        self.assertEqual(
            attachments.get(credit_note.invoice_pdf_report_id.name),
            credit_note.invoice_pdf_report_id.checksum,
        )

    def test_final_invoice_email_includes_all_credit_note_pdfs(self):
        """The final invoice email delivers every consumed advance credit."""
        order, first_downpayment = self._create_order_with_downpayment()
        second_downpayment = self._create_downpayment(order, 25)
        (invoice,) = order._create_invoices(final=True)
        credit_notes = (
            first_downpayment.reversal_move_ids | second_downpayment.reversal_move_ids
        )
        self.assertEqual(len(credit_notes), 2)
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        invoice.action_post()

        (note,) = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "line_note"
        )
        for credit_note in credit_notes:
            self.assertIn(credit_note.name, note.name)

        wizard = (
            self.env["account.move.send.wizard"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"sending_methods": ["email"]})
        )
        wizard.action_send_and_print()

        message = self.env["mail.message"].search(
            [("model", "=", "account.move"), ("res_id", "=", invoice.id)],
            order="id desc",
            limit=1,
        )
        attachments = {
            (attachment.name, attachment.checksum)
            for attachment in message.attachment_ids
        }
        for credit_note in credit_notes:
            self.assertTrue(credit_note.invoice_pdf_report_id)
            self.assertIn(
                (
                    credit_note.invoice_pdf_report_id.name,
                    credit_note.invoice_pdf_report_id.checksum,
                ),
                attachments,
            )

    def test_credit_note_pdf_error_blocks_invoice_email(self):
        """A missing advance credit PDF keeps the final invoice email unsent."""
        order, _advance_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        invoice.action_post()
        wizard = (
            self.env["account.move.send.wizard"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"sending_methods": ["email"]})
        )

        # A provider outage is simulated here: the customer must never
        # receive the invoice email missing part of the legal document set.
        with patch.object(
            type(invoice),
            "_l10n_pt_ensure_advance_credit_note_pdfs",
            autospec=True,
            side_effect=UserError("Credit note PDF unavailable"),
        ):
            with self.assertRaisesRegex(UserError, "Credit note PDF unavailable"):
                wizard.action_send_and_print()
            wizard.action_send_and_print(allow_fallback_pdf=True)

        self.assertFalse(
            invoice.message_ids.filtered(
                lambda message: self.partner in message.partner_ids
            )
        )

    def test_paid_downpayment_credit_applies_to_final_invoice(self):
        order, downpayment_invoice = self._create_order_with_downpayment()
        payment = (
            self.env["account.payment.register"]
            .with_context(
                active_model="account.move", active_ids=downpayment_invoice.ids
            )
            .create({})
            ._create_payments()
        )
        self.assertEqual(downpayment_invoice.payment_state, "paid")
        (invoice,) = order._create_invoices(final=True)
        credit_note = downpayment_invoice.reversal_move_ids

        # With the advance already paid, confirming the credit note
        # assigns its credit to the invoice consuming the advance right
        # away, even though the invoice is still a draft.
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        self.assertEqual(credit_note.amount_residual, 0)
        invoice.action_post()

        self.assertEqual(credit_note.amount_residual, 0)
        self.assertAlmostEqual(
            invoice.amount_residual,
            invoice.amount_total - credit_note.amount_total,
            places=2,
        )
        self.assertTrue(payment)

    def test_reinvoicing_after_cancel_requires_new_credit_note(self):
        """A replacement invoice gets a new credit after cancelling the old one."""
        order, downpayment_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)
        (credit_note,) = downpayment_invoice.reversal_move_ids
        invoice.button_cancel()

        # The credit note still belongs to the cancelled invoice, so it
        # cannot silently move to a replacement invoice.
        with (
            self.assertRaisesRegex(UserError, "already linked"),
            self.env.cr.savepoint(),
        ):
            order._create_invoices(final=True)

        # Cancelling it closes the old document flow. Invoicing again
        # creates a fresh credit note for the replacement invoice.
        credit_note.button_cancel()
        (new_invoice,) = order._create_invoices(final=True)

        self.assertEqual(len(downpayment_invoice.reversal_move_ids), 2)
        self.assertEqual(credit_note.l10n_pt_advance_payment_invoice_id, invoice)
        (new_credit_note,) = downpayment_invoice.reversal_move_ids - credit_note
        self.assertEqual(
            new_credit_note.l10n_pt_advance_payment_invoice_id, new_invoice
        )

    def test_reinvoicing_reattaches_orphaned_credit_note(self):
        # Regression: deleting the draft final invoice and invoicing again
        # left the credit note orphaned, since Odoo does not regenerate
        # the deduction lines and the credit was never assigned.
        order, downpayment_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)
        (credit_note,) = downpayment_invoice.reversal_move_ids

        invoice.unlink()
        (new_invoice,) = order._create_invoices(final=True)

        # The existing credit note is re-attached to the new invoice and
        # no duplicate is created.
        self.assertEqual(
            len(downpayment_invoice.reversal_move_ids),
            1,
            "a second credit note was created for the same advance payment",
        )
        self.assertEqual(credit_note.l10n_pt_advance_payment_invoice_id, new_invoice)

        # Confirming assigns the credit even though the invoice is a draft.
        new_invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        self.assertEqual(credit_note.amount_residual, 0)

    def test_credit_note_ref_names_reversed_invoice(self):
        order, downpayment_invoice = self._create_order_with_downpayment()

        order._create_invoices(final=True)

        credit_note = downpayment_invoice.reversal_move_ids
        self.assertIn(f"Reversal of: {downpayment_invoice.name}", credit_note.ref or "")
