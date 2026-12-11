# Copyright (C) 2023 Open Source Integrators (<http://www.opensourceintegrators.com>)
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
                    self.env._("Open credit note")
                    if len(credit_notes) == 1
                    else self.env._("Open credit notes")
                ),
                "action": credit_notes._get_records_action(
                    name=(
                        self.env._("Advance Payment Credit Note")
                        if len(credit_notes) == 1
                        else self.env._("Advance Payment Credit Notes")
                    )
                ),
            }
            # One banner row carrying both actions: the primary link opens
            # the credit notes, the button-styled secondary action confirms
            # them in one click (the second action is rendered by this
            # module's extension of the actionable errors widget).
            alerts["l10n_pt_advance_payment_credit_note"]["action2_text"] = self.env._(
                "Confirm"
            )
            alerts["l10n_pt_advance_payment_credit_note"]["action_call2"] = (
                "account.move",
                "action_confirm_l10n_pt_advance_payment_credit_notes",
                self.ids,
            )
        return alerts

    def _create_downpayment_credit_notes(self):
        """Move applied down payments from the invoice to credit notes."""
        self.ensure_one()
        invoice_lines = self.invoice_line_ids.sorted(
            key=lambda line: (line.sequence, line.id)
        )
        downpayment_lines = invoice_lines.filtered(
            lambda line: line.is_downpayment and line.price_subtotal < 0
        )
        if not downpayment_lines:
            return
        downpayment_invoices = (
            downpayment_lines._get_downpayment_lines().move_id - self
        ).filtered(lambda move: move.state != "cancel")
        if not downpayment_invoices:
            return
        credit_notes = downpayment_invoices._reverse_moves()
        credit_notes.l10n_pt_advance_payment_invoice_id = self.id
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
        """Reconcile the credit note with the documents it compensates.

        The credit note reverses the advance payment invoice because the
        final invoice already charges that amount: it first compensates
        the reversed invoice open balance; credit left over (the advance
        was already paid) is applied to the invoice consuming the advance.
        Receivable lines already fully reconciled are skipped, so running
        it again is a no-op.
        """
        self.ensure_one()
        # Odoo 20 reconciles draft journal items, so the credit can be
        # assigned to a still draft invoice; cancel entries are the only
        # ones exigibility rules reject.
        counterparts = (
            self.reversed_entry_id | self.l10n_pt_advance_payment_invoice_id
        ).filtered(lambda move: move.state != "cancel" and move != self)
        for counterpart in counterparts:
            lines = (self.line_ids | counterpart.line_ids).filtered(
                lambda line: (
                    line.account_id.account_type == "asset_receivable"
                    and not line.reconciled
                )
            )
            for account in lines.account_id:
                lines.filtered(
                    lambda line, account=account: line.account_id == account
                ).reconcile()

    def _get_l10n_pt_advance_payment_credit_notes(self):
        return self.l10n_pt_advance_payment_credit_note_ids.filtered(
            lambda move: move.state == "draft"
        )
