# Copyright (C) 2026 Open Source Integrators (<http://www.opensourceintegrators.com>)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class L10nPtAdvancePaymentConfirm(models.TransientModel):
    _name = "l10n.pt.advance.payment.confirm"
    _description = "Confirm Advance Payment Credit Notes"

    move_ids = fields.Many2many(
        "account.move",
        string="Invoices",
        required=True,
    )
    credit_note_ids = fields.Many2many(
        "account.move",
        relation="l10n_pt_advance_payment_confirm_note_rel",
        string="Credit Notes",
        required=True,
    )

    def action_confirm(self):
        self.ensure_one()
        self.credit_note_ids.action_post()
        self.move_ids.with_context(
            l10n_pt_skip_advance_payment_credit_note_check=True
        ).action_post()
        return {"type": "ir.actions.act_window_close"}
