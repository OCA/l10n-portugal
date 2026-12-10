# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
# Reference: https://github.com/bitmario/invoicexpress-api-python

import logging

from odoo import exceptions, fields, models

_logger = logging.getLogger(__name__)

# AT transport document type -> InvoiceXpress endpoint/document
# vocabulary. Guias are unvalued transport documents: lines go out at
# zero price, like the InvoiceXpress prior art.
TRANSPORT_DOC_TYPES = {
    "GT": "transport",
    "GR": "shipping",
    "GD": "devolution",
}


# pylint: disable=consider-merging-classes-inherited
class L10nPtFiscalProviderInvoiceXpress(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    # -- Document type ------------------------------------------------------

    def _transport_document_type(self, picking):
        """AT transport code for a picking, or False when unsupported.

        The operation type's ``l10n_pt_doc_type`` decides; only the
        types InvoiceXpress issues through its transports/shippings/
        devolutions endpoints qualify.
        """
        picking.ensure_one()
        doc_type = picking.picking_type_id.l10n_pt_doc_type or picking.l10n_pt_doc_type
        return doc_type if doc_type in TRANSPORT_DOC_TYPES else False

    # -- l10n_pt.fiscal.provider contract (stock sources) --------------------

    def _is_available(self, record):
        if self.code != "invoicexpress":
            return super()._is_available(record)
        # ``record`` is the fiscal configuration record: an
        # ``account.journal`` for invoices/receipts or a
        # ``stock.picking.type`` for transport documents. Operation
        # types carry no journal type/country, so availability is the
        # company fiscal country plus the API credentials; the document
        # type check happens at issuance.
        if record._name == "stock.picking.type":
            company = record.company_id.sudo()
            return bool(
                company.account_fiscal_country_id.code == "PT"
                and company.invoicexpress_account_name
                and company.invoicexpress_api_key
            )
        return super()._is_available(record)

    def _get_document_type(self, document):
        if self.code != "invoicexpress":
            return super()._get_document_type(document)
        if document._name == "stock.picking":
            return self._transport_document_type(document)
        return super()._get_document_type(document)

    def _check_document_before_issue(self, document):
        if self.code != "invoicexpress":
            return super()._check_document_before_issue(document)
        if document._name != "stock.picking":
            return super()._check_document_before_issue(document)
        document.ensure_one()
        if not document.partner_id.country_id:
            raise exceptions.UserError(
                self.env._("Please set the country of the partner.")
            )
        if not self._transport_document_type(document):
            raise exceptions.UserError(
                self.env._(
                    "InvoiceXpress issues only transport documents "
                    "(GT/GR/GD) on deliveries; %(type)s is not "
                    "supported on operation type %(ptype)s.",
                    type=(
                        document.picking_type_id.l10n_pt_doc_type
                        or document.l10n_pt_doc_type
                        or self.env._("none")
                    ),
                    ptype=document.picking_type_id.display_name,
                )
            )
        if (
            document.l10npt_has_tax_exempt_lines
            and not document.l10npt_vat_exempt_reason
        ):
            raise exceptions.UserError(
                self.env._("A tax exemption reason must be provided.")
            )

    def _create_fiscal_document(self, document):
        if self.code != "invoicexpress":
            return super()._create_fiscal_document(document)
        if document._name != "stock.picking":
            return super()._create_fiscal_document(document)
        picking = document
        picking.ensure_one()
        picking.check_access("write")
        if picking.l10n_pt_doc_provider_id != self:
            raise exceptions.UserError(
                self.env._(
                    "The document %(doc)s is not assigned to the "
                    "InvoiceXpress provider.",
                    doc=picking.display_name,
                )
            )
        if picking.state != "done":
            raise exceptions.UserError(
                self.env._(
                    "Validate the delivery before issuing the "
                    "InvoiceXpress transport document."
                )
            )
        self._check_document_before_issue(picking)
        doc_type = self._transport_document_type(picking)
        doctype = TRANSPORT_DOC_TYPES[doc_type]
        config = picking.picking_type_id
        payload = picking._prepare_invoicexpress_vals()
        response = self._call(
            config, f"{doctype}s.json", "POST", payload=payload
        ).json()
        values = response.get(doctype)
        remote_id = values and values.get("id")
        if not remote_id:
            raise exceptions.UserError(
                self.env._(
                    "Something went wrong: the InvoiceXpress response "
                    "is missing the document id."
                )
            )
        permalink = values.get("permalink")
        response1 = self._call(
            config,
            f"{doctype}s/{remote_id}/change-state.json",
            "PUT",
            payload={doctype: {"state": "finalized"}},
        ).json()
        values1 = response1.get(doctype)
        seqnum = values1 and values1.get("inverted_sequence_number")
        if not seqnum:
            raise exceptions.UserError(
                self.env._(
                    "Something went wrong: the InvoiceXpress response"
                    " is missing a sequence number."
                )
            )
        # ``additional`` moves the picking's document pointer to the
        # newest guia; the registry keeps every issued document.
        picking._l10n_pt_store_document(
            remote_id, f"{doc_type} {seqnum}", additional=True
        )
        self._register_transport_document(
            picking, doc_type, remote_id, seqnum, permalink
        )

    def _register_transport_document(
        self, picking, doc_type, remote_id, seqnum, permalink
    ):
        """Store the issued guia in the fiscal registry.

        Every provider-issued transport document gets a
        ``document_kind = "transport"`` row; several rows may share the
        same ``related_ref`` picking.
        """
        picking.ensure_one()
        number = f"{doc_type} {seqnum}"
        vals = {
            "provider": self.code,
            "company_id": picking.company_id.id,
            "doc_type": doc_type,
            "document_kind": "transport",
            "remote_id": str(remote_id),
            "name": number,
            "date": fields.Date.to_date(picking.date_done or picking.scheduled_date)
            or fields.Date.context_today(picking),
            "currency_id": picking.company_id.currency_id.id,
            "preview_url": permalink or False,
        }
        try:
            self.env["l10n_pt.fiscal.document"].sudo()._register_document(
                vals, source=picking
            )
        except Exception:
            # The remote document is already issued; a registry failure
            # must not roll the validation back and wedge every retry.
            # The picking still carries the provider identity through
            # l10n_pt_doc_id; only the audit row is lost.
            _logger.exception(
                "InvoiceXpress transport document %s could not be "
                "registered in the fiscal registry",
                remote_id,
            )

    def _cancel_fiscal_document(self, document):
        if self.code != "invoicexpress":
            return super()._cancel_fiscal_document(document)
        if document._name != "stock.picking":
            return super()._cancel_fiscal_document(document)
        picking = document
        picking.ensure_one()
        documents = picking._l10n_pt_fiscal_documents()
        if not documents:
            return
        config = picking.picking_type_id
        for fiscal_document in documents.sorted("id"):
            doctype = TRANSPORT_DOC_TYPES.get(fiscal_document.doc_type)
            if not doctype:
                continue
            remote_id = fiscal_document.remote_id
            detail = self._call(
                config,
                f"{doctype}s/{remote_id}.json",
                "GET",
                raise_errors=False,
            )
            if detail.status_code == 200:
                try:
                    state = detail.json().get(doctype, {}).get("state")
                except ValueError:
                    state = None
                if state == "annulled":
                    fiscal_document.action_cancel()
                    continue
            self._call(
                config,
                f"{doctype}s/{remote_id}/change-state.json",
                "PUT",
                payload={doctype: {"state": "annulled"}},
            )
            fiscal_document.action_cancel()

    def _get_fiscal_document_pdf(self, document):
        if self.code != "invoicexpress":
            return super()._get_fiscal_document_pdf(document)
        if document._name != "stock.picking":
            return super()._get_fiscal_document_pdf(document)
        picking = document
        picking.ensure_one()
        picking.check_access("read")
        if picking.l10n_pt_doc_provider_id != self or not picking.l10n_pt_doc_id:
            return
        doc_type = self._transport_document_type(picking)
        if not doc_type:
            return
        doctype = TRANSPORT_DOC_TYPES[doc_type]
        try:
            response = self._call(
                picking.picking_type_id,
                f"{doctype}s/{picking.l10n_pt_doc_id}.pdf",
                "GET",
                raise_errors=False,
            )
        except Exception:
            _logger.info(
                "InvoiceXpress transport document %s PDF unavailable",
                picking.l10n_pt_doc_id,
                exc_info=True,
            )
            return
        if response.status_code == 200 and isinstance(response.content, bytes):
            return response.content
