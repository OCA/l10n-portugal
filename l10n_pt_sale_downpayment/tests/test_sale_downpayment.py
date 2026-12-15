# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import Command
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
        cls.partner = cls.env["res.partner"].create({"name": "Customer"})
        cls.product = cls.env["product.product"].create(
            {"name": "Product", "list_price": 100.0}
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
        wizard = self.env["sale.advance.payment.inv"].create(
            {
                "sale_order_ids": [Command.set(order.ids)],
                "advance_payment_method": "percentage",
                "amount": 50,
            }
        )
        downpayment_invoice = wizard._create_invoices(order)
        downpayment_invoice.action_post()
        return order, downpayment_invoice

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

        # The Down Payments section stays as anchor for a note naming
        # the credited advance payment invoice and the open amount.
        (section,) = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "line_section"
        )
        (note,) = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "line_note"
        )
        self.assertEqual(note.sequence, section.sequence + 1)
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

    def test_credit_note_reconciles_unpaid_downpayment_invoice(self):
        order, downpayment_invoice = self._create_order_with_downpayment()
        (invoice,) = order._create_invoices(final=True)
        credit_note = downpayment_invoice.reversal_move_ids

        # Confirming the credit note compensates the still unpaid
        # down payment invoice it reverses.
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()

        self.assertTrue(
            credit_note.line_ids.filtered(
                lambda line: line.account_id.account_type == "asset_receivable"
            ).reconciled
        )
        self.assertEqual(downpayment_invoice.payment_state, "reversed")
        self.assertEqual(credit_note.amount_residual, 0)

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
        # leaves its credit open: journal items of draft moves cannot
        # be reconciled, so nothing can be assigned while the invoice
        # consuming the advance is still a draft.
        invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        self.assertEqual(credit_note.state, "posted")
        self.assertNotEqual(credit_note.amount_residual, 0)
        invoice.with_context(
            l10n_pt_skip_advance_payment_credit_note_check=True
        ).action_post()

        # Posting the invoice assigns the open credit to it.
        self.assertEqual(credit_note.amount_residual, 0)
        self.assertAlmostEqual(
            invoice.amount_residual,
            invoice.amount_total - credit_note.amount_total,
            places=2,
        )
        self.assertTrue(payment)

    def test_credit_note_posted_after_invoice_reconciles(self):
        order, downpayment_invoice = self._create_order_with_downpayment()
        payment = (
            self.env["account.payment.register"]
            .with_context(
                active_model="account.move", active_ids=downpayment_invoice.ids
            )
            .create({})
            ._create_payments()
        )
        self.assertTrue(payment)
        (invoice,) = order._create_invoices(final=True)
        credit_note = downpayment_invoice.reversal_move_ids

        # If the invoice ends up posted before the credit note,
        # confirming the credit note still assigns its credit to it.
        invoice.with_context(
            l10n_pt_skip_advance_payment_credit_note_check=True
        ).action_post()
        credit_note.action_post()

        self.assertEqual(credit_note.amount_residual, 0)
        self.assertAlmostEqual(
            invoice.amount_residual,
            invoice.amount_total - credit_note.amount_total,
            places=2,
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

        # Confirming the credit note and posting the invoice assigns
        # the credit to it.
        new_invoice.action_confirm_l10n_pt_advance_payment_credit_notes()
        new_invoice.with_context(
            l10n_pt_skip_advance_payment_credit_note_check=True
        ).action_post()
        self.assertEqual(credit_note.amount_residual, 0)

    def test_credit_note_ref_names_reversed_invoice(self):
        order, downpayment_invoice = self._create_order_with_downpayment()

        order._create_invoices(final=True)

        credit_note = downpayment_invoice.reversal_move_ids
        self.assertIn(f"Reversal of: {downpayment_invoice.name}", credit_note.ref or "")
