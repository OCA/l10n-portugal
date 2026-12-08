# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
# Reference: https://github.com/bitmario/invoicexpress-api-python

import json
import logging
import pprint
import re
from urllib.parse import urlsplit

import requests
from werkzeug.urls import url_join

from odoo import exceptions, fields, models

_logger = logging.getLogger(__name__)

# AT document type -> InvoiceXpress endpoint/document vocabulary.
INVOICEXPRESS_DOC_TYPES = {
    "FT": "invoice",
    "FR": "invoice_receipt",
    "FS": "simplified_invoice",
    "NC": "credit_note",
    "ND": "debit_note",
}
# Journal document type selection -> AT code.
JOURNAL_DOC_TYPES = {
    "invoice": "FT",
    "invoice_receipt": "FR",
    "simplified_invoice": "FS",
}
DOC_TYPE_PREFIXES = {
    "FT": "FT",
    "FR": "FR",
    "FS": "FS",
    "NC": "NC",
    "ND": "ND",
}


def _archive_invoicexpress_providers(records):
    # Provider rows are kept for history; uninstalling the adapter
    # archives them so journals stop offering a dead provider.
    records.sudo().write({"active": False})


# pylint: disable=consider-merging-classes-inherited
class L10nPtFiscalProviderInvoiceXpress(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    code = fields.Selection(
        selection_add=[("invoicexpress", "InvoiceXpress")],
        ondelete={"invoicexpress": _archive_invoicexpress_providers},
    )

    # -- Configuration ------------------------------------------------------

    def _get_config(self, journal):
        journal.check_access("read")
        company = journal.company_id.sudo()
        account_name = company.invoicexpress_account_name
        api_key = company.invoicexpress_api_key
        if not account_name or not api_key:
            raise exceptions.UserError(
                self.env._(
                    "Set the InvoiceXpress account name and API key "
                    "in the company settings."
                )
            )
        if not re.fullmatch(
            r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", account_name
        ):
            raise exceptions.UserError(
                self.env._(
                    "Enter a valid InvoiceXpress account name on journal %(journal)s.",
                    journal=journal.display_name,
                )
            )
        return {"account_name": account_name, "api_key": api_key}

    def _build_url(self, config, path):
        base_url = "https://{}.app.invoicexpress.com/".format(config["account_name"])
        return url_join(base_url, path)

    def _build_headers(self, config, headers_add=None):
        headers = {"content-type": "application/json", "accept": "application/json"}
        if headers_add:
            headers.update(headers_add)
        return headers

    def _build_params(self, config, params_add):
        params = {"api_key": config["api_key"]}
        if params_add:
            params.update(params_add)
        return params

    def _check_http_status(self, response):
        """
        You can perform up to 100 requests per minute for each Account. If you exceed
        this limit, you'll get a 429 Too Many Requests response for subsequent requests.

        We recommend you handle 429 responses so your integration retries requests
        automatically.
        """
        # TODO: implement request rate limit
        if response.status_code not in [200, 201]:
            errors = []
            json_data = None
            try:
                if response.content:
                    json_data = response.json()
                    errors = json_data.get("errors", [])
            except ValueError:
                # Response doesn't contain JSON, use text content or empty errors
                if response.text:
                    errors = [response.text]

            if isinstance(errors, list) and len(errors) > 0:
                msg = "\n".join(
                    "- " + (x.get("error") if isinstance(x, dict) else str(x))
                    for x in errors
                )
            elif isinstance(errors, dict):
                msg = errors.get("error", False) or repr(errors)
            elif json_data:
                # If we have JSON but no errors field, show the whole response
                msg = repr(json_data)
            else:
                # Handle empty responses or provide a more descriptive message
                msg = response.text or ""

            raise exceptions.ValidationError(
                self.env._(
                    "Error running API request (%(status_code)s %(reason)s):\n%(json)s",
                    status_code=response.status_code,
                    reason=response.reason,
                    json=msg,
                )
            )

    def _call(
        self,
        journal,
        endpoint,
        verb="GET",
        headers=None,
        params=None,
        payload=None,
        raise_errors=True,
    ):
        config = self._get_config(journal)
        request_url = self._build_url(config, endpoint)
        request_headers = self._build_headers(config, headers)
        request_params = self._build_params(config, params)
        request_data = payload and json.dumps(payload) or ""
        _logger.debug(
            "\nRequest for %s %s:\n%s",
            request_url,
            verb,
            pprint.pformat(payload, indent=1),
        )
        response = requests.request(
            verb,
            request_url,
            params=request_params,
            data=request_data,
            headers=request_headers,
            timeout=15,
        )
        try:
            response_data = (
                pprint.pformat(response.json(), indent=1)
                if response.text.startswith("{")
                else response.text
            )
        except ValueError:
            response_data = response.text
        _logger.debug("\nResponse %s: %s", response.status_code, response_data)
        if raise_errors:
            self._check_http_status(response)
        return response

    # -- l10n_pt.fiscal.provider contract ------------------------------------

    def _is_available(self, journal):
        if self.code != "invoicexpress":
            return super()._is_available(journal)
        company = journal.company_id.sudo()
        return bool(
            journal._name == "account.journal"
            and journal.country_code == "PT"
            and company.invoicexpress_api_key
            and company.invoicexpress_account_name
            and JOURNAL_DOC_TYPES.get(journal.invoicexpress_doc_type)
        )

    def _get_document_type(self, document):
        if self.code != "invoicexpress":
            return super()._get_document_type(document)
        if document._name != "account.move":
            return False
        if document.move_type == "out_refund":
            return "NC"
        if document.move_type == "out_invoice" and document.debit_origin_id:
            return "ND"
        return (
            JOURNAL_DOC_TYPES.get(document.journal_id.invoicexpress_doc_type) or False
        )

    def _check_document_before_issue(self, document):
        if self.code != "invoicexpress":
            return super()._check_document_before_issue(document)
        document.ensure_one()
        if document._name != "account.move":
            return
        if document.journal_id.l10n_pt_doc_provider_id != self:
            raise exceptions.UserError(
                self.env._(
                    "The journal %(journal)s is not assigned to the "
                    "InvoiceXpress provider.",
                    journal=document.journal_id.display_name,
                )
            )
        if not self._is_available(document.journal_id):
            raise exceptions.UserError(
                self.env._(
                    "InvoiceXpress is not configured for journal %(journal)s: "
                    "set the account name, API key and document type.",
                    journal=document.journal_id.display_name,
                )
            )
        document._validate_invoicexpress_nonnegative_lines()
        document._validate_invoicexpress_tax_exemption()
        if document.l10n_pt_doc_type == "ND":
            document._prepare_invoicexpress_debit_reference(document.debit_origin_id)

    def _create_fiscal_document(self, document):
        if self.code != "invoicexpress":
            return super()._create_fiscal_document(document)
        document.ensure_one()
        document.check_access("write")
        if document._name != "account.move":
            return
        if document.l10n_pt_doc_provider_id != self:
            raise exceptions.UserError(
                self.env._(
                    "The document %(doc)s is not assigned to the "
                    "InvoiceXpress provider.",
                    doc=document.display_name,
                )
            )
        if document.state != "posted":
            raise exceptions.UserError(
                self.env._(
                    "Post the invoice before issuing the InvoiceXpress document."
                )
            )
        if document.l10n_pt_doc_id:
            return
        self._check_document_before_issue(document)
        doc_type = document.l10n_pt_doc_type
        doctype = INVOICEXPRESS_DOC_TYPES.get(doc_type)
        if not doctype:
            raise exceptions.UserError(
                self.env._(
                    "InvoiceXpress cannot issue %(type)s documents.",
                    type=doc_type or "?",
                )
            )
        payload = document._prepare_invoicexpress_vals()
        response = self._call(
            document.journal_id, f"{doctype}s.json", "POST", payload=payload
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
            document.journal_id,
            f"{doctype}s/{remote_id}/change-state.json",
            "PUT",
            payload={"invoice": {"state": "finalized"}},
            raise_errors=True,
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
        prefix = DOC_TYPE_PREFIXES.get(doc_type)
        doc_number = f"{prefix} {seqnum}" if prefix else seqnum
        document._l10n_pt_store_document(
            remote_id, doc_number, extra={"invoicexpress_remote_doc_type": doctype}
        )
        self._register_fiscal_document(
            document, doc_type, remote_id, doc_number, permalink, payload
        )
        document.message_post(
            body=self.env._(
                "InvoiceXpress record has been created for this document:"
                "<ul><li>Id: %(doc_id)s</li><li>Number: %(number)s</li></ul>",
                doc_id=remote_id,
                number=doc_number,
            )
        )
        if document.payment_reference == document.name:
            document.payment_reference = doc_number

    def _register_fiscal_document(
        self, document, doc_type, remote_id, number, permalink, payload
    ):
        """Store the issued document in the fiscal registry."""
        vals = {
            "provider": self.code,
            "company_id": document.company_id.id,
            "doc_type": doc_type,
            "document_kind": "invoice",
            "remote_id": str(remote_id),
            "name": number or False,
            "date": document.invoice_date or document.date,
            "currency_id": document.currency_id.id,
            "amount_total": document.amount_total,
            "preview_url": permalink or False,
            "referencia_externa": payload.get("proprietary_uid"),
        }
        try:
            # Reuse the move's cached PDF attachment — the registry
            # links it instead of duplicating the bytes.
            attachment = document._l10n_pt_ensure_document_pdf()
        except Exception:
            _logger.info(
                "InvoiceXpress document %s PDF unavailable",
                remote_id,
                exc_info=True,
            )
            attachment = None
        if attachment:
            vals["pdf_attachment_id"] = attachment.id
        try:
            self.env["l10n_pt.fiscal.document"].sudo()._register_document(
                vals, source=document
            )
        except Exception:
            # The remote document is already issued; a registry failure
            # must not roll the posting back and wedge every retry.
            _logger.exception(
                "InvoiceXpress document %s could not be registered "
                "in the fiscal registry",
                remote_id,
            )

    def _get_fiscal_document_pdf(self, document):
        if self.code != "invoicexpress":
            return super()._get_fiscal_document_pdf(document)
        document.ensure_one()
        document.check_access("read")
        if document.l10n_pt_doc_provider_id != self or not document.l10n_pt_doc_id:
            return
        try:
            response = self._call(
                document.journal_id,
                f"api/pdf/{document.l10n_pt_doc_id}.json",
                "GET",
                raise_errors=False,
            )
        except requests.exceptions.JSONDecodeError:
            return
        if response.status_code != 200:
            return
        try:
            payload = response.json()
        except ValueError:
            return
        output = payload.get("output") if isinstance(payload, dict) else None
        pdf_url = output.get("pdfUrl") if isinstance(output, dict) else None
        if not isinstance(pdf_url, str):
            return
        try:
            url = urlsplit(pdf_url)
            port = url.port
        except ValueError:
            return
        # InvoiceXpress provides a signed URL; never forward the API key
        # or follow redirects. The host is not restricted: the provider
        # may move the PDFs between buckets and services over time.
        if (
            url.scheme != "https"
            or url.username is not None
            or url.password is not None
            or port not in (None, 443)
        ):
            return
        try:
            pdf = requests.get(pdf_url, timeout=15, allow_redirects=False)
        except requests.RequestException:
            return
        if pdf.status_code == 200 and pdf.content.startswith(b"%PDF-"):
            return pdf.content

    # -- InvoiceXpress extras -------------------------------------------------

    def _settle_document(self, document):
        """Mark the provider document as paid/settled."""
        self.ensure_one()
        if self.code != "invoicexpress":
            return
        # Legacy VAT MOSS documents keep their remote vocabulary on the
        # move; everything else resolves from the AT document type.
        doctype = document.invoicexpress_remote_doc_type or INVOICEXPRESS_DOC_TYPES.get(
            document.l10n_pt_doc_type
        )
        if not doctype or not document.l10n_pt_doc_id:
            return
        response = self._call(
            document.journal_id,
            f"{doctype}s/{document.l10n_pt_doc_id}/change-state.json",
            "PUT",
            payload={"invoice": {"state": "settled"}},
            raise_errors=True,
        ).json()
        if not response.get(doctype, {}).get("inverted_sequence_number"):
            raise exceptions.UserError(
                self.env._(
                    "Something went wrong: the InvoiceXpress response"
                    " is missing a sequence number."
                )
            )
        document.message_post(
            body=self.env._("InvoiceXpress record has been modified to Paid.")
        )
