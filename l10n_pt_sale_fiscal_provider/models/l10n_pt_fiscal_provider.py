# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import hashlib
import json

from odoo import exceptions, models


class L10nPtFiscalProvider(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    def _get_sale_document_type(self, order, report_name):
        """Return the fiscal document type a printed sale report represents.

        The type follows the report being printed, not a stored choice:
        the quotation report issues OR on draft/sent orders and NE once
        confirmed, while the pro-forma report always issues PF. Returns
        ``False`` when the report or order state has no fiscal meaning.
        """
        return order._l10n_pt_sale_doc_type_for_report(report_name)

    def _get_sale_document_types(self, order):
        """Return the AT document types the adapter can issue for this order."""
        return ()

    def _get_sale_payload(self, order, doc_type):
        """Return the canonical payload issued for this document type.

        The payload identifies the fiscal content of the document; its
        hash is stored on the registry row so a later print can tell
        whether the stored PDF still matches the order. Providers that
        cannot describe their payload return ``None`` and their documents
        are always reused, never reissued automatically.
        """
        return

    def _get_sale_payload_hash(self, order, doc_type):
        """Hash the canonical payload, or ``False`` when untracked."""
        if not (payload := self._get_sale_payload(order, doc_type)):
            return False
        canonical = json.dumps(payload, sort_keys=True, default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _issue_sale_fiscal_document(self, order, doc_type):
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
