# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import exceptions, fields, models


class L10nPtSaleFiscalCancel(models.TransientModel):
    _name = "l10n_pt.sale.fiscal.cancel"
    _description = "Annul Fiscal Sales Document"

    fiscal_document_id = fields.Many2one(
        "l10n_pt.fiscal.document", required=True, readonly=True
    )
    reason = fields.Char(required=True)

    def action_confirm(self):
        """Annul only the selected active fiscal document on its original provider."""
        self.ensure_one()
        self.check_access("write")
        reason = (self.reason or "").strip()
        if not reason:
            raise exceptions.UserError(self.env._("Enter an annulment reason."))
        document = self.fiscal_document_id
        order = document._l10n_pt_get_writable_sale_order()
        order.lock_for_update()
        document.lock_for_update()
        document._l10n_pt_check_sale_cancellable()

        provider = document._l10n_pt_get_original_sale_provider()
        order._l10n_pt_serialize_sale_history_change()
        provider._void_sale_fiscal_document(order, document, reason)
        document.sudo().write(
            {
                "state": "cancel",
                "pdf_attachment_id": False,
                "preview_url": False,
                "l10n_pt_sale_cancel_reason": reason,
                "l10n_pt_sale_cancelled_by": self.env.user.id,
                "l10n_pt_sale_cancelled_date": fields.Datetime.now(),
            }
        )
        return {"type": "ir.actions.act_window_close"}
