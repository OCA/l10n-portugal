# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models


class L10nPtMoveCancel(models.TransientModel):
    _name = "l10n_pt.move.cancel"
    _description = "Cancel Journal Entry"

    move_ids = fields.Many2many(
        "account.move",
        string="Journal Entries",
        required=True,
    )
    reason = fields.Char(
        required=True,
        help="Short cancel reason for the Tax Authority (max. 50 characters)",
    )

    def action_cancel(self):
        self.ensure_one()
        # The reason travels in the context so button_cancel and the
        # provider's _cancel_fiscal_document can read it without
        # changing the contract signature.
        self.move_ids.with_context(
            l10n_pt_doc_cancel_reason=self.reason
        ).button_cancel()
        return {"type": "ir.actions.act_window_close"}
