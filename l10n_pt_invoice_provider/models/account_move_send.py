# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, models
from odoo.exceptions import UserError


class AccountMoveSend(models.AbstractModel):
    _inherit = "account.move.send"

    @api.model
    def _hook_invoice_document_before_pdf_report_render(self, invoice, invoice_data):
        super()._hook_invoice_document_before_pdf_report_render(invoice, invoice_data)
        if invoice_data.get("error") or not invoice._l10n_pt_requires_provider_pdf():
            return
        old_pdf = invoice.invoice_pdf_report_id
        try:
            attachment = invoice._l10n_pt_stored_document_pdf()
        except UserError as error:
            if invoice.l10n_pt_doc_permalink:
                # No stored PDF: the email carries the provider link instead.
                invoice_data["l10n_pt_doc_link_fallback"] = True
                invoice_data["mail_body"] = (invoice_data.get("mail_body") or "") + str(
                    self.env["ir.qweb"]._render(
                        "l10n_pt_invoice_provider.email_document_link",
                        {
                            "permalink": invoice.l10n_pt_doc_permalink,
                            "link_label": self.env._(
                                "Open the certified legal document"
                            ),
                        },
                    )
                )
            else:
                invoice_data["error"] = {"error_title": str(error), "retry": True}
                invoice_data["error_but_continue"] = False
        else:
            if (
                old_pdf
                and old_pdf != attachment
                and "mail_attachments_widget" in invoice_data
            ):
                invoice_data["mail_attachments_widget"] = [
                    item
                    for item in invoice_data["mail_attachments_widget"]
                    if str(item.get("id")) != str(old_pdf.id) or item.get("manual")
                ]

    @api.model
    def _prepare_invoice_pdf_report(self, invoices_data):
        # Flag the send pipeline so provider moves missing a stored PDF get a
        # placeholder stream; the email carries the provider link instead.
        return super(
            AccountMoveSend, self.with_context(l10n_pt_send_pdf_render=True)
        )._prepare_invoice_pdf_report(invoices_data)

    @api.model
    def _hook_invoice_document_after_pdf_report_render(self, invoice, invoice_data):
        result = super()._hook_invoice_document_after_pdf_report_render(
            invoice, invoice_data
        )
        if invoice_data.pop("l10n_pt_doc_link_fallback", False):
            # The rendered placeholder PDF is discarded: the email carries
            # the provider link instead of a document attachment.
            invoice_data.pop("pdf_attachment_values", None)
        return result

    @api.model
    def _generate_invoice_fallback_documents(self, invoices_data):
        return super()._generate_invoice_fallback_documents(
            {
                move: data
                for move, data in invoices_data.items()
                if not move._l10n_pt_requires_provider_pdf()
            }
        )
