# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import Command, fields, models
from odoo.tools import format_amount


class AccountMove(models.Model):
    _inherit = "account.move"

    l10n_pt_advance_payment_invoice_id = fields.Many2one(
        "account.move",
        string="Advance Payment Invoice",
        index=True,
        copy=False,
        readonly=True,
        check_company=True,
    )
    l10n_pt_advance_payment_credit_note_ids = fields.One2many(
        "account.move",
        "l10n_pt_advance_payment_invoice_id",
        string="Advance Payment Credit Notes",
    )

    def action_post(self):
        # Applied advance payments must be credited before the invoice
        # is validated, or the customer is charged for them twice.
        if not self.env.context.get("l10n_pt_skip_advance_payment_credit_note_check"):
            credit_notes = self._get_l10n_pt_advance_payment_credit_notes()
            if credit_notes:
                wizard = self.env["l10n.pt.advance.payment.confirm"].create(
                    {
                        "move_ids": [Command.set(self.ids)],
                        "credit_note_ids": [Command.set(credit_notes.ids)],
                    }
                )
                return {
                    "name": self.env._("Confirm Advance Payment Credit Note"),
                    "type": "ir.actions.act_window",
                    "res_model": "l10n.pt.advance.payment.confirm",
                    "res_id": wizard.id,
                    "view_mode": "form",
                    "target": "new",
                }
        res = super().action_post()
        credit_notes = self.filtered("l10n_pt_advance_payment_invoice_id")
        credit_notes |= self.l10n_pt_advance_payment_credit_note_ids
        for credit_note in credit_notes.filtered(lambda move: move.state == "posted"):
            credit_note._reconcile_advance_payment()
        return res

    def action_confirm_l10n_pt_advance_payment_credit_notes(self):
        # Quick action for the draft invoice banner: post the pending
        # advance payment credit notes without posting the invoice.
        for move in self:
            move._get_l10n_pt_advance_payment_credit_notes().action_post()

    def _get_alerts(self):
        alerts = super()._get_alerts()
        credit_notes = self._get_l10n_pt_advance_payment_credit_notes()
        if credit_notes:
            alerts["l10n_pt_advance_payment_credit_note"] = {
                "level": "warning",
                "message": (
                    self.env._("Advance Payment credit note to confirm")
                    if len(credit_notes) == 1
                    else self.env._("Advance Payment credit notes to confirm")
                ),
                "action_text": (
                    self.env._("Confirm credit note")
                    if len(credit_notes) == 1
                    else self.env._("Confirm credit notes")
                ),
                "action_call": (
                    "account.move",
                    "action_confirm_l10n_pt_advance_payment_credit_notes",
                    self.ids,
                ),
            }
        return alerts

    def _create_downpayment_credit_notes(self):
        """Move applied down payments from the invoice to credit notes.

        The credit notes are created reversing the advance invoices, or
        re-attached when they already exist: deleting a draft final
        invoice orphans them, and Odoo does not regenerate the deduction
        lines when invoicing the order again.
        """
        self.ensure_one()
        invoice_lines = self.invoice_line_ids.sorted(
            key=lambda line: (line.sequence, line.id)
        )
        downpayment_lines = invoice_lines.filtered(
            lambda line: line.is_downpayment and line.price_subtotal < 0
        )
        # The advance invoices are the posted invoices of the order down
        # payment lines; deduction lines have negative quantities and the
        # credit notes reversing them are refunds, so neither qualifies.
        downpayment_invoices = (
            self.line_ids.sale_line_ids.order_id.order_line.filtered(
                lambda line: line.is_downpayment and not line.display_type
            )
            .invoice_lines.filtered(lambda line: line.quantity > 0)
            .move_id.filtered(
                lambda move: (
                    move.move_type == "out_invoice"
                    and move.state == "posted"
                    and move not in self
                )
            )
        )
        if not downpayment_invoices:
            return
        credit_notes = self.env["account.move"]
        to_reverse = self.env["account.move"]
        for dp_invoice in downpayment_invoices:
            # Reuse an existing credit note rather than crediting the
            # advance twice: a deleted draft final invoice drops its link
            # here but leaves the reversal behind.
            existing = dp_invoice.reversal_move_ids.filtered(
                lambda move: move.state != "cancel"
            )
            if existing:
                credit_notes |= existing
            else:
                to_reverse |= dp_invoice
        credit_notes |= to_reverse._reverse_moves(
            [
                {"ref": self.env._("Reversal of: %s", dp_invoice.name)}
                for dp_invoice in to_reverse
            ]
        )
        # Re-attaching never steals a credit note already consumed by
        # another invoice.
        credit_notes.filtered(
            lambda move: not move.l10n_pt_advance_payment_invoice_id
        ).l10n_pt_advance_payment_invoice_id = self.id
        if not downpayment_lines:
            return
        # The "Down Payments" section is the section line directly
        # before the first applied down payment line; it stays as the
        # anchor for the note replacing the removed lines.
        ordered_lines = list(invoice_lines)
        first_downpayment = ordered_lines.index(downpayment_lines[0])
        section = (
            ordered_lines[first_downpayment - 1]
            if first_downpayment
            and ordered_lines[first_downpayment - 1].display_type == "line_section"
            else self.env["account.move.line"]
        )
        downpayment_lines.unlink()
        invoice_lines = self.invoice_line_ids.sorted(
            key=lambda line: (line.sequence, line.id)
        )
        last_product_index = max(
            (
                index
                for index, line in enumerate(invoice_lines)
                if line.display_type == "product"
            ),
            default=-1,
        )
        self.env["account.move.line"].browse(
            invoice_lines.ids[last_product_index + 1 :]
        ).filtered(
            lambda line: (
                line.display_type in ("line_section", "line_subsection")
                and line != section
            )
        ).unlink()
        if not section:
            return
        paid_amount = sum(credit_notes.mapped("amount_total"))
        note = self.env["account.move.line"].create(
            {
                "move_id": self.id,
                "display_type": "line_note",
                "name": self.env._(
                    "Advance payment of %(amount)s already invoiced "
                    "(%(invoices)s) and credited; "
                    "open amount to pay: %(open_amount)s",
                    amount=format_amount(self.env, paid_amount, self.currency_id),
                    invoices=", ".join(downpayment_invoices.mapped("name")),
                    open_amount=format_amount(
                        self.env,
                        self.amount_total - paid_amount,
                        self.currency_id,
                    ),
                ),
                "quantity": 0,
                "price_unit": 0,
            }
        )
        ordered_lines = [
            line
            for line in self.invoice_line_ids.sorted(
                key=lambda line: (line.sequence, line.id)
            )
            if line != note
        ]
        ordered_lines.insert(ordered_lines.index(section) + 1, note)
        for sequence, line in enumerate(ordered_lines):
            line.sequence = sequence

    def _reconcile_advance_payment(self):
        """Apply the advance credit note to the invoice consuming the advance.

        Core ``_post`` first reconciles reversal moves with their reversed
        entries. That is not the advance payment flow: the advance invoice
        remains the customer's debt for the advance, paid or not, while its
        credit note is the advance deduction applied to the final invoice.
        Undo only that reversal reconciliation; payments already made on
        the advance invoice are preserved. Then apply the credit to the
        invoice consuming the advance. Odoo 20 reconciles draft journal
        items, so the credit applies even while that invoice is a draft.
        Reconciled lines are skipped, so running it again is a no-op.
        """
        self.ensure_one()
        invoice = self.l10n_pt_advance_payment_invoice_id
        if not invoice or invoice.state == "cancel":
            return
        self._l10n_pt_unreconcile_reversed_entry()
        lines = (self.line_ids | invoice.line_ids).filtered(
            lambda line: (
                line.account_id.account_type == "asset_receivable"
                and not line.reconciled
            )
        )
        for group_lines in lines.grouped(
            lambda line: (line.account_id, line.currency_id)
        ).values():
            group_lines.reconcile()

    def _l10n_pt_unreconcile_reversed_entry(self):
        """Detach only the automatic reconciliation with the reversed invoice."""
        self.ensure_one()
        reversed_move = self.reversed_entry_id
        if not reversed_move:
            return
        receivable_lines = self.line_ids.filtered(
            lambda line: line.account_id.account_type == "asset_receivable"
        )
        partials = (
            receivable_lines.matched_debit_ids | receivable_lines.matched_credit_ids
        )
        partials.filtered(
            lambda partial: (
                partial.debit_move_id.move_id == reversed_move
                or partial.credit_move_id.move_id == reversed_move
            )
        ).unlink()

    def _get_l10n_pt_advance_payment_credit_notes(self):
        return self.l10n_pt_advance_payment_credit_note_ids.filtered(
            lambda move: move.state == "draft"
        )
