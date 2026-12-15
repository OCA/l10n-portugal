# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import exceptions, models


class L10nPtFiscalProvider(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    def _get_sale_document_types(self, order):
        """Return the AT document types the adapter can issue for this order."""
        return ()

    def _issue_sale_fiscal_document(self, order):
        """Return registry values (including remote ID and number) after issuance."""
        raise exceptions.UserError(
            self.env._(
                "%(provider)s does not support issuing fiscal sales documents.",
                provider=self.name,
            )
        )

    def _get_sale_fiscal_document_pdf(self, order, fiscal_document):
        """Fetch the PDF for the specified registry row."""
        return self._get_fiscal_document_pdf(order, remote_id=fiscal_document.remote_id)

    def _void_sale_fiscal_document(self, order, fiscal_document, reason):
        """Annul this specific remote document or raise if annulment failed."""
        raise exceptions.UserError(
            self.env._(
                "%(provider)s does not support annulling fiscal sales documents.",
                provider=self.name,
            )
        )
