# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, models
from odoo.exceptions import UserError


class AccountMoveSend(models.AbstractModel):
    _inherit = "account.move.send"

    @api.model
    def _hook_invoice_document_before_pdf_report_render(self, invoice, invoice_data):
        super()._hook_invoice_document_before_pdf_report_render(invoice, invoice_data)
        if invoice_data.get("error"):
            return
        # Missing credit note PDFs are prepared only when the document
        # package is emailed; other consumers expose PDFs already stored.
        if "email" not in invoice_data.get("sending_methods", []):
            return
        try:
            invoice._l10n_pt_ensure_advance_credit_note_pdfs(invoice_data["pdf_report"])
        except UserError as error:
            # The customer expects the credit notes in the email: a missing
            # PDF is a per-invoice error rather than a silent omission.
            invoice_data["error"] = {"error_title": str(error), "retry": True}
            invoice_data["error_but_continue"] = False
            invoice_data["l10n_pt_block_pdf_fallback"] = True

    @api.model
    def _generate_invoice_fallback_documents(self, invoices_data):
        # Advance credit notes are part of the legal document package: keep
        # invoices missing one in error instead of emailing a fallback PDF
        # without the complete document set.
        fallback_invoices_data = {
            invoice: invoice_data
            for invoice, invoice_data in invoices_data.items()
            if not invoice_data.get("l10n_pt_block_pdf_fallback")
        }
        return super()._generate_invoice_fallback_documents(fallback_invoices_data)

    @api.model
    def _get_placeholder_mail_attachments_data(
        self, move, invoice_edi_format=None, extra_edis=None, pdf_report=None
    ):
        results = super()._get_placeholder_mail_attachments_data(
            move,
            invoice_edi_format=invoice_edi_format,
            extra_edis=extra_edis,
            pdf_report=pdf_report,
        )
        credit_notes = move.l10n_pt_advance_payment_credit_note_ids.filtered(
            lambda credit_note: (
                credit_note.state == "posted" and not credit_note.invoice_pdf_report_id
            )
        )
        for credit_note in credit_notes:
            filename = credit_note._get_invoice_report_filename(report=pdf_report)
            results.append(
                {
                    "id": f"placeholder_credit_note_{credit_note.id}_{filename}",
                    "name": filename,
                    "mimetype": "application/pdf",
                    "placeholder": True,
                }
            )
        return results

    @api.model
    def _get_invoice_extra_attachments(self, move):
        attachments = super()._get_invoice_extra_attachments(move)
        credit_notes = move.l10n_pt_advance_payment_credit_note_ids.filtered(
            lambda credit_note: credit_note.state == "posted"
        )
        return attachments | credit_notes.invoice_pdf_report_id
