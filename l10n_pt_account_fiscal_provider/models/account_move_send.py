# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, models
from odoo.exceptions import UserError


class AccountMoveSend(models.AbstractModel):
    _inherit = "account.move.send"

    @api.model
    def _hook_invoice_document_before_pdf_report_render(self, invoice, invoice_data):
        super()._hook_invoice_document_before_pdf_report_render(invoice, invoice_data)
        if invoice_data.get("error") or not invoice._l10n_pt_uses_provider_pdf():
            return
        try:
            invoice._l10n_pt_stored_document_pdf()
        except UserError as error:
            # Provider moves never render locally: a missing stored PDF is a
            # per-invoice error, not a QWeb failure for the whole batch.
            invoice_data["error"] = {"error_title": str(error), "retry": True}
            invoice_data["error_but_continue"] = False

    @api.model
    def _generate_invoice_fallback_documents(self, invoices_data):
        # Provider moves are excluded: the proforma fallback would render a
        # local PDF of a certified document.
        return super()._generate_invoice_fallback_documents(
            {
                move: data
                for move, data in invoices_data.items()
                if not move._l10n_pt_uses_provider_pdf()
            }
        )
