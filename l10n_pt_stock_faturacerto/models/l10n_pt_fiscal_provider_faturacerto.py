# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
# Reference: https://faturacerto.pt/documentacao/api (OpenAPI 3.1)


from odoo import models


# pylint: disable=consider-merging-classes-inherited
class L10nPtFiscalProviderFaturacerto(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    # -- l10n_pt.fiscal.provider contract (stock sources) -------------------

    def _is_available(self, record):
        if self.code != "faturacerto":
            return super()._is_available(record)
        # ``record`` is the fiscal configuration record: an
        # ``account.journal`` for invoices/receipts or a
        # ``stock.picking.type`` for transport documents. Operation
        # types carry no journal type/country, so availability is the
        # company fiscal country plus the API key; the document type
        # check happens at issuance.
        if record._name == "stock.picking.type":
            company = record.company_id.sudo()
            return bool(
                company.account_fiscal_country_id.code == "PT"
                and company.l10n_pt_faturacerto_api_key
            )
        return super()._is_available(record)

    def _get_document_type(self, document):
        if self.code != "faturacerto":
            return super()._get_document_type(document)
        if document._name == "stock.picking":
            return self._transport_document_type(document)
        return super()._get_document_type(document)

    def _check_document_before_issue(self, document):
        if self.code != "faturacerto":
            return super()._check_document_before_issue(document)
        if document._name == "stock.picking":
            return self._check_transport_document(document)
        return super()._check_document_before_issue(document)

    def _create_fiscal_document(self, document):
        if self.code != "faturacerto":
            return super()._create_fiscal_document(document)
        if document._name == "stock.picking":
            return self._create_transport_document(document)
        return super()._create_fiscal_document(document)

    def _cancel_fiscal_document(self, document):
        if self.code != "faturacerto":
            return super()._cancel_fiscal_document(document)
        if document._name == "stock.picking":
            return self._cancel_transport_documents(document)
        return super()._cancel_fiscal_document(document)
