# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
# Reference: https://github.com/bitmario/invoicexpress-api-python

import json
import logging
import pprint
import re
import time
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
        try:
            response = requests.request(
                verb,
                request_url,
                params=request_params,
                data=request_data,
                headers=request_headers,
                timeout=15,
            )
        except requests.RequestException as error:
            # Transport failures (timeout, DNS, connection reset) carry
            # no HTTP status, so raise_errors cannot apply: they always
            # surface as a retryable user error instead of escaping as
            # a raw 500. A repost is safe — the deterministic
            # proprietary_uid keeps a retried issuance from minting a
            # duplicate remote document.
            raise exceptions.UserError(
                self.env._(
                    "Could not connect to InvoiceXpress: %(error)s\n"
                    "Check the connection and try again.",
                    error=error,
                )
            ) from error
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
        if journal._name != "account.journal" or journal.country_code != "PT":
            return False
        if not (company.invoicexpress_api_key and company.invoicexpress_account_name):
            return False
        # Sale journals need the document type pick; bank journals only
        # issue payment receipts, which carry no such configuration.
        if journal.type == "bank":
            return True
        return bool(JOURNAL_DOC_TYPES.get(journal.invoicexpress_doc_type))

    def _auto_create_payment_receipts(self, journal):
        if self.code != "invoicexpress":
            return super()._auto_create_payment_receipts(journal)
        # Automatic RG issuance is a per-company option.
        return journal.company_id.invoicexpress_auto_receipt

    def _get_document_type(self, document):
        if self.code != "invoicexpress":
            return super()._get_document_type(document)
        if document._name == "account.payment":
            # Receipts (RG) liquidate money received; outbound payments
            # carry no fiscal document.
            return "RG" if document.payment_type == "inbound" else False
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

    def _get_draft_document_pdf(self, document):
        if self.code != "invoicexpress":
            return super()._get_draft_document_pdf(document)
        document.ensure_one()
        if (
            document._name != "account.move"
            or document.state != "draft"
            or document.l10n_pt_doc_provider_id != self
            or document.l10n_pt_doc_id
        ):
            return None
        doctype = INVOICEXPRESS_DOC_TYPES.get(document.l10n_pt_doc_type)
        if not doctype:
            return None
        remote_id = self._sync_remote_draft(document, doctype)
        # The draft PDF renders asynchronously, so the first preview
        # after a create or update almost always answers 202 — retry
        # briefly inside the print action instead of failing it.
        for attempt in range(4):
            try:
                return self._get_fiscal_document_pdf(document, remote_id=remote_id)
            except exceptions.UserError:
                if attempt == 3:
                    raise
                time.sleep(2)

    def _create_fiscal_document(self, document):
        if self.code != "invoicexpress":
            return super()._create_fiscal_document(document)
        document.ensure_one()
        document.check_access("write")
        if document._name == "account.payment":
            return self._create_receipt(document)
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
        # A previewed document already exists remotely as a draft: the
        # issuance finalizes it in place, refreshing the content first —
        # anything edited after the last preview must reach the certified
        # document. A draft deleted on the backend falls through to a
        # fresh creation.
        draft_id = document.invoicexpress_draft_id
        permalink = None
        remote_id = None
        if draft_id:
            response = self._call(
                document.journal_id,
                f"{doctype}s/{draft_id}.json",
                "PUT",
                payload=payload,
                raise_errors=False,
            )
            if response.status_code == 200:
                remote_id = draft_id
                values = response.json().get(doctype) or {}
                permalink = values.get("permalink")
            elif response.status_code != 404:
                raise exceptions.UserError(
                    self.env._(
                        "InvoiceXpress error %(code)s updating the draft: %(error)s",
                        code=response.status_code,
                        error=response.text,
                    )
                )
        if not remote_id:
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
        document.invoicexpress_draft_id = False
        document._l10n_pt_store_document(
            remote_id, doc_number, extra={"invoicexpress_remote_doc_type": doctype}
        )
        self._register_fiscal_document(
            document, doc_type, remote_id, doc_number, permalink, payload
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

    def _fetch_pdf_on_post_invoice(self, document):
        if self.code != "invoicexpress":
            return super()._fetch_pdf_on_post_invoice(document)
        # The api/pdf endpoint is only hit on demand (Print); posting
        # must not add provider round-trips to issuance.
        return False

    def _fetch_pdf_on_cancel(self, document):
        if self.code != "invoicexpress":
            return super()._fetch_pdf_on_cancel(document)
        # Annulment regenerates the PDF asynchronously: the immediate
        # fetch always answers 202, so it is only attempted on demand
        # (Print), when the copy has had time to render.
        return False

    def _get_fiscal_document_pdf(self, document, remote_id=None):
        if self.code != "invoicexpress":
            return super()._get_fiscal_document_pdf(document, remote_id=remote_id)
        document.ensure_one()
        document.check_access("read")
        remote_id = remote_id or document.l10n_pt_doc_id
        if not remote_id:
            return
        # The provider field is live-computed on payments and comes up
        # empty once a cancel unreconciled the settled invoices; the
        # registry row for this remote_id still records the issuer.
        provider = document.l10n_pt_doc_provider_id or (
            document._l10n_pt_registry_provider(remote_id=remote_id)
        )
        if provider != self:
            return
        return self._fetch_document_pdf(document.journal_id, remote_id)

    def _fetch_document_pdf(self, config, remote_id):
        """Download a remote document's PDF through the pdf endpoint.

        ``config`` is the credentials carrier — a journal for accounting
        documents, an operation type for transport documents. Returns
        the PDF bytes or ``None`` when unavailable; a 202 means the
        provider is still generating it and surfaces as a UserError.
        """
        try:
            response = self._call(
                config, f"api/pdf/{remote_id}.json", "GET", raise_errors=False
            )
        except requests.exceptions.JSONDecodeError:
            return
        if response.status_code == 202:
            raise exceptions.UserError(
                self.env._(
                    "The InvoiceXpress PDF is still being generated. "
                    "Try again in a moment."
                )
            )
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
        return self._download_pdf_url(pdf_url)

    def _download_pdf_url(self, pdf_url):
        """Fetch a provider-signed PDF URL; plain HTTPS only, no redirects."""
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

    # -- Receipts (RG) -------------------------------------------------------

    def _sync_remote_draft(self, move, doctype):
        """Create or refresh the remote draft mirroring the move content.

        Returns the remote draft id. A draft deleted on the backend is
        recreated transparently.
        """
        payload = move._prepare_invoicexpress_vals()
        draft_id = move.invoicexpress_draft_id
        if draft_id:
            response = self._call(
                move.journal_id,
                f"{doctype}s/{draft_id}.json",
                "PUT",
                payload=payload,
                raise_errors=False,
            )
            if response.status_code == 200:
                return draft_id
            if response.status_code != 404:
                raise exceptions.UserError(
                    self.env._(
                        "InvoiceXpress error %(code)s updating the draft: %(error)s",
                        code=response.status_code,
                        error=response.text,
                    )
                )
        response = self._call(
            move.journal_id, f"{doctype}s.json", "POST", payload=payload
        )
        values = response.json().get(doctype) or {}
        remote_id = values.get("id")
        if not remote_id:
            raise exceptions.UserError(
                self.env._(
                    "Something went wrong: the InvoiceXpress response "
                    "is missing the document id."
                )
            )
        move.invoicexpress_draft_id = str(remote_id)
        return move.invoicexpress_draft_id

    def _delete_remote_draft(self, move):
        """Best-effort deletion of the remote draft mirroring the move.

        The draft preview is a disposable artifact — a provider outage
        must never block the local cancel or delete, so failures only
        log. The InvoiceXpress API has no DELETE for documents, but
        drafts accept a ``deleted`` state transition.
        """
        move.ensure_one()
        draft_id = move.invoicexpress_draft_id
        if not draft_id:
            return
        try:
            doctype = INVOICEXPRESS_DOC_TYPES.get(move.l10n_pt_doc_type)
            if doctype:
                response = self._call(
                    move.journal_id,
                    f"{doctype}s/{draft_id}/change-state.json",
                    "PUT",
                    payload={"invoice": {"state": "deleted"}},
                    raise_errors=False,
                )
                if response.status_code != 200:
                    _logger.warning(
                        "InvoiceXpress draft %s deletion answered %s",
                        draft_id,
                        response.status_code,
                    )
        except Exception:
            _logger.warning(
                "Failed deleting InvoiceXpress draft %s", draft_id, exc_info=True
            )
        move.invoicexpress_draft_id = False

    def _create_receipt(self, payment):
        """Issue the RG receipts liquidating the payment's invoices.

        InvoiceXpress receipts are per-document: each one is created by
        registering a (partial) payment on the liquidated invoice
        through ``POST /documents/{id}/partial_payments.json``. A
        payment settling several invoices therefore issues one receipt
        per invoice; the payment's document pointer ends on the last
        one and the fiscal registry carries the full list.
        """
        payment.ensure_one()
        if payment.l10n_pt_doc_id:
            return
        lines = payment._l10n_pt_receipt_lines()
        if not lines:
            # ``action_post`` reaches here before any reconciliation
            # exists; the receipt is issued later by the partial
            # reconcile hook once the settled documents are known.
            return
        journal = payment._l10n_pt_fiscal_journal()
        if not self._is_available(journal):
            raise exceptions.UserError(
                self.env._(
                    "InvoiceXpress is not configured for journal %(journal)s: "
                    "set the account name and API key on the company.",
                    journal=journal.display_name,
                )
            )
        for index, move in enumerate(sorted(lines, key=lambda m: (m.date, m.id))):
            amount = lines[move]
            remote_id, doc_number, permalink = self._send_receipt(
                journal, payment, move, amount
            )
            payment._l10n_pt_store_document(
                remote_id, doc_number, additional=bool(index)
            )
            self._register_receipt_document(
                payment, remote_id, doc_number, permalink, amount
            )

    def _send_receipt(self, journal, payment, move, amount):
        """Register the (partial) payment on one invoice and return the
        created receipt's id, number and permalink."""
        partial_payment = {
            "amount": amount,
            "payment_date": payment.date.strftime("%d/%m/%Y"),
            "payment_mechanism": self._receipt_mechanism(payment),
        }
        if payment.memo or payment.payment_reference:
            partial_payment["note"] = payment.memo or payment.payment_reference
        response = self._call(
            journal,
            f"documents/{move.l10n_pt_doc_id}/partial_payments.json",
            "POST",
            payload={"partial_payment": partial_payment},
        ).json()
        values = response.get("receipt") or {}
        remote_id = values.get("id")
        seqnum = values.get("inverted_sequence_number")
        if not remote_id or not seqnum:
            raise exceptions.UserError(
                self.env._(
                    "Something went wrong: the InvoiceXpress response "
                    "is missing the receipt identifier or sequence number."
                )
            )
        return remote_id, f"RG {seqnum}", values.get("permalink")

    def _cancel_receipt(self, payment):
        """Void the payment's receipts through ``PUT /receipts/{id}/change-state``.

        A payment settling several invoices carries one receipt per
        invoice; the fiscal registry rows are the list to annul. Rows
        are written best-effort at issuance, so a payment without them
        falls back to the single document pointer.
        """
        payment.ensure_one()
        # Idempotent: the cancel cascade can void twice (the state write
        # and its recompute both pass through the payment write hook);
        # the audit timestamp is the local record of the first annulment.
        if not payment.l10n_pt_doc_id or payment.l10n_pt_doc_cancelled_date:
            return
        reason = self._l10n_pt_cancel_reason()
        rows = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [
                    ("related_ref", "=", f"{payment._name},{payment.id}"),
                    ("document_kind", "=", "receipt"),
                    ("state", "=", "done"),
                ]
            )
        )
        if rows:
            for row in rows:
                self._void_remote_receipt(payment, row.remote_id, reason)
            rows.action_cancel()
        else:
            self._void_remote_receipt(payment, payment.l10n_pt_doc_id, reason)
            self._cancel_fiscal_document_record(payment)

    def _void_remote_receipt(self, payment, remote_id, reason):
        # Idempotent like _void_remote_invoice: a receipt already
        # cancelled remotely counts as voided so retries do not fail.
        if (
            self._remote_document_status(payment.journal_id, "receipt", remote_id)
            == "canceled"
        ):
            return
        self._call(
            payment.journal_id,
            f"receipts/{remote_id}/change-state.json",
            "PUT",
            payload={"receipt": {"state": "canceled", "message": reason}},
            raise_errors=True,
        )

    @staticmethod
    def _receipt_mechanism(payment):
        """Map the Odoo payment method to the SAF-T payment mechanism."""
        code = payment.payment_method_line_id.payment_method_id.code
        if code in ("check_printing", "pdc"):
            return "CH"
        return "NU" if payment.journal_id.type == "cash" else "TB"

    def _register_receipt_document(self, payment, remote_id, number, permalink, amount):
        """Store the issued receipt in the fiscal registry."""
        vals = {
            "provider": self.code,
            "company_id": payment.company_id.id,
            "doc_type": "RG",
            "document_kind": "receipt",
            "remote_id": str(remote_id),
            "name": number or False,
            "date": payment.date,
            "currency_id": payment.currency_id.id,
            "amount_total": amount,
            "preview_url": permalink or False,
        }
        try:
            self.env["l10n_pt.fiscal.document"].sudo()._register_document(
                vals, source=payment
            )
        except Exception:
            # The remote receipt is already issued; a registry failure
            # must not roll the reconciliation back and wedge every retry.
            _logger.exception(
                "InvoiceXpress receipt %s could not be registered "
                "in the fiscal registry",
                remote_id,
            )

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

    def _cancel_fiscal_document(self, document):
        """Void the provider document ("anular")."""
        self.ensure_one()
        if self.code != "invoicexpress":
            return super()._cancel_fiscal_document(document)
        document.ensure_one()
        document.check_access("write")
        if document._name == "account.payment":
            return self._cancel_receipt(document)
        if document._name != "account.move":
            return
        doctype = document.invoicexpress_remote_doc_type or INVOICEXPRESS_DOC_TYPES.get(
            document.l10n_pt_doc_type
        )
        if not doctype or not document.l10n_pt_doc_id:
            return
        self._void_remote_invoice(document, doctype, document.l10n_pt_doc_id)
        self._cancel_fiscal_document_record(document)

    def _cancel_fiscal_document_row(self, fiscal_document):
        if self.code != "invoicexpress":
            return super()._cancel_fiscal_document_row(fiscal_document)
        document = fiscal_document.related_ref
        if not document:
            return super()._cancel_fiscal_document_row(fiscal_document)
        if (
            document._name == "account.payment"
            and fiscal_document.document_kind == "receipt"
            and fiscal_document.remote_id
        ):
            reason = self._l10n_pt_cancel_reason()
            self._void_remote_receipt(document, fiscal_document.remote_id, reason)
        elif document._name == "account.move":
            doctype = (
                INVOICEXPRESS_DOC_TYPES.get(fiscal_document.doc_type)
                or document.invoicexpress_remote_doc_type
            )
            if not doctype or not fiscal_document.remote_id:
                return super()._cancel_fiscal_document_row(fiscal_document)
            self._void_remote_invoice(document, doctype, fiscal_document.remote_id)
        else:
            return super()._cancel_fiscal_document_row(fiscal_document)
        fiscal_document.action_cancel()

    def _void_remote_invoice(self, document, doctype, remote_id):
        """Void one remote invoice-family document; already-canceled
        counts as voided so retries stay idempotent."""
        if (
            self._remote_document_status(document.journal_id, doctype, remote_id)
            == "canceled"
        ):
            return
        # The API requires a cancellation reason; the cancel wizard
        # supplies it via context, other callers get the generic fallback.
        reason = self._l10n_pt_cancel_reason()
        if len(reason) > 50:
            raise exceptions.UserError(
                self.env._(
                    "The cancellation reason is longer than 50 characters; "
                    "shorten it before cancelling %(doc)s.",
                    doc=document.display_name,
                )
            )
        self._call(
            document.journal_id,
            f"{doctype}s/{remote_id}/change-state.json",
            "PUT",
            payload={"invoice": {"state": "canceled", "message": reason}},
            raise_errors=True,
        )

    def _remote_document_status(self, config, doctype, remote_id):
        """Remote status of one document ("final", "canceled", ...).

        ``config`` is the credentials carrier — a journal for
        accounting documents, an operation type for transport
        documents. Returns the remote ``status`` (``"final"``,
        ``"canceled"``, ...), or ``None`` when the document cannot be
        read (non-200 or unparsable payload); transport failures still
        raise ``UserError``. Callers treat ``None`` as "attempt the
        transition anyway" so the API reports the real error.
        """
        detail = self._call(
            config, f"{doctype}s/{remote_id}.json", "GET", raise_errors=False
        )
        if detail.status_code != 200:
            return None
        try:
            values = detail.json().get(doctype)
        except ValueError:
            return None
        if not isinstance(values, dict):
            return None
        status = values.get("status")
        return status if isinstance(status, str) else None
