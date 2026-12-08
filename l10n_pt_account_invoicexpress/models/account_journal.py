# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, exceptions, fields, models


class AccountJournal(models.Model):
    _inherit = "account.journal"

    invoicexpress_doc_type = fields.Selection(
        [
            ("invoice", "Invoice"),
            ("invoice_receipt", "Invoices Receipt"),
            ("simplified_invoice", "Simplified Invoice"),
            ("none", "No InvoiceXpress document"),
        ],
        help="Select the type of legal invoice document"
        " to be created by InvoiceXpress.",
    )
    invoicexpress_provider_code = fields.Selection(
        related="l10n_pt_doc_provider_id.code"
    )

    @api.constrains(
        "l10n_pt_doc_provider_id",
        "invoicexpress_doc_type",
        "company_id",
    )
    def _check_invoicexpress_config(self):
        # A journal on the InvoiceXpress provider must be fully
        # configured; a partial setup would post invoices without a
        # legal document and no warning. Credentials live on the
        # company (Settings → Portugal Certified Invoicing).
        for journal in self.filtered(
            lambda j: j.l10n_pt_doc_provider_id.code == "invoicexpress"
        ):
            company = journal.company_id.sudo()
            if (
                journal.invoicexpress_doc_type in (False, "none")
                or not company.invoicexpress_account_name
                or not company.invoicexpress_api_key
            ):
                raise exceptions.UserError(
                    self.env._(
                        "Journal %(journal)s uses the InvoiceXpress "
                        "provider: set the document type and configure "
                        "the account name and API key in the company "
                        "settings, or select another provider.",
                        journal=journal.display_name,
                    )
                )
