# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging
import re
import time
from datetime import datetime
from math import isfinite
from urllib.parse import parse_qsl, urlsplit

import requests

from odoo import fields, models
from odoo.exceptions import UserError

# Seconds between PDF rendering retries: estimates generate
# asynchronously and answer 202 until the document is ready.
_PDF_RETRY_DELAY = 2

ESTIMATE_ENDPOINTS = {"OR": "quotes", "PF": "proformas"}
ESTIMATE_CLIENT_FIELDS = {
    "name",
    "code",
    "email",
    "address",
    "city",
    "postal_code",
    "country",
    "fiscal_id",
    "website",
    "phone",
}
ESTIMATE_DATE_FORMAT = "%d/%m/%Y"
S3_HOST = re.compile(
    r"(?:[a-z0-9][a-z0-9.-]*\.)?"
    r"s3(?:[.-](?:dualstack\.)?[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+)?"
    r"\.amazonaws\.com"
)

_logger = logging.getLogger(__name__)


class FiscalProviderSaleInvoiceXpress(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    def _is_available(self, order):
        if self.code != "invoicexpress" or order._name != "sale.order":
            return super()._is_available(order)
        company = order.company_id.sudo()
        return bool(
            company.account_fiscal_country_id.code == "PT"
            and company.invoicexpress_account_name
            and company.invoicexpress_api_key
        )

    def _get_sale_document_types(self, order):
        if self.code != "invoicexpress" or order._name != "sale.order":
            return super()._get_sale_document_types(order)
        return tuple(ESTIMATE_ENDPOINTS)

    def _get_sale_document_type(self, order, report_name):
        if self.code != "invoicexpress" or order._name != "sale.order":
            return super()._get_sale_document_type(order, report_name)
        doc_type = super()._get_sale_document_type(order, report_name)
        # InvoiceXpress has no order-note endpoint: a confirmed order
        # prints as an OR quotation estimate instead of an NE.
        return "OR" if doc_type == "NE" else doc_type

    def _get_sale_payload(self, order, doc_type):
        if self.code != "invoicexpress" or order._name != "sale.order":
            return super()._get_sale_payload(order, doc_type)
        payload = self._invoicexpress_estimate_content(order)
        payload["reference"] = self._invoicexpress_sale_reference(order)
        payload["client"] = self._invoicexpress_sale_client_vals(order)
        return payload

    def _invoicexpress_sale_reference(self, order):
        """Business reference for the estimate, not an idempotency key.

        New versions of the same order share it: the sale order number
        plus the customer reference, so a changed ``client_order_ref``
        also changes the payload hash and forces reissuance.
        """
        reference = order.name
        if order.client_order_ref:
            reference = f"{order.name} / {order.client_order_ref}"
        return reference

    def _issue_sale_fiscal_document(self, order, doc_type):
        if self.code != "invoicexpress" or order._name != "sale.order":
            return super()._issue_sale_fiscal_document(order, doc_type)
        endpoint = ESTIMATE_ENDPOINTS.get(doc_type)
        if not endpoint:
            raise UserError(
                self.env._(
                    "InvoiceXpress supports only quotations (OR) and proformas (PF)."
                )
            )
        reference = self._invoicexpress_sale_reference(order)
        issue_date, estimate = self._prepare_invoicexpress_estimate(order, reference)
        provider_account = self._get_config(order)["account_name"].lower()

        estimate["client"] = {"id": self._get_invoicexpress_sale_client(order)}
        remote_id, issued = self._create_invoicexpress_estimate(
            order, endpoint, estimate, provider_account
        )
        return self._invoicexpress_sale_registry_values(
            doc_type, issue_date, reference, provider_account, remote_id, issued
        )

    def _create_invoicexpress_estimate(
        self, order, endpoint, estimate, provider_account
    ):
        """Create one estimate and finalize it only after validating the draft."""
        reference = estimate["reference"]
        root = _estimate_root_key(endpoint)
        draft = self._request_invoicexpress_estimate(
            order, f"{endpoint}.json", "POST", {root: estimate}
        )
        remote_id = _numeric_remote_id(draft.get("id"))
        if not remote_id:
            raise self._invoicexpress_issuance_error(reference, provider_account, None)
        self._check_invoicexpress_draft_total(order, remote_id, draft.get("total"))

        issued = self._request_invoicexpress_estimate(
            order,
            f"{endpoint}/{remote_id}/change-state.json",
            "PUT",
            {root: {"state": "finalized"}},
        )
        return remote_id, issued

    def _invoicexpress_sale_registry_values(
        self, doc_type, issue_date, reference, provider_account, remote_id, issued
    ):
        """Build the row only from a final response for the expected remote ID."""
        number = issued.get("inverted_sequence_number")
        if (
            _numeric_remote_id(issued.get("id")) != remote_id
            or issued.get("status") != "final"
            or not isinstance(number, str)
            or not number.strip()
        ):
            raise self._invoicexpress_issuance_error(
                reference, provider_account, remote_id
            )
        # The request date is authoritative if the provider omits it.
        if provider_date := issued.get("date"):
            try:
                issue_date = datetime.strptime(
                    f"{provider_date} +0000", f"{ESTIMATE_DATE_FORMAT} %z"
                ).date()
            except (TypeError, ValueError):
                raise self._invoicexpress_issuance_error(
                    reference, provider_account, remote_id
                ) from None
        atcud = issued.get("atcud")
        return {
            "remote_id": remote_id,
            "provider_account": provider_account,
            "name": f"{doc_type} {number.strip()}",
            "date": issue_date,
            "atcud": atcud if isinstance(atcud, str) else False,
            "preview_url": _trusted_invoicexpress_url(issued.get("permalink")),
            "referencia_externa": reference,
        }

    def _void_sale_fiscal_document(self, order, fiscal_document, reason):
        if self.code != "invoicexpress" or order._name != "sale.order":
            return super()._void_sale_fiscal_document(order, fiscal_document, reason)
        endpoint, remote_id = self._get_invoicexpress_sale_document_identity(
            order, fiscal_document
        )
        result = self._request_invoicexpress_estimate(
            order,
            f"{endpoint}/{remote_id}/change-state.json",
            "PUT",
            {_estimate_root_key(endpoint): {"state": "canceled", "message": reason}},
        )
        # A lost PUT response or a transition error may mean that the estimate
        # was already canceled. Only accept that outcome if GET confirms it.
        if not _is_canceled_estimate(result, remote_id):
            result = self._request_invoicexpress_estimate(
                order, f"{endpoint}/{remote_id}.json", "GET"
            )
            if not _is_canceled_estimate(result, remote_id):
                raise UserError(
                    self.env._(
                        "InvoiceXpress did not confirm that estimate %(id)s was "
                        "canceled. Check its status in InvoiceXpress before retrying.",
                        id=remote_id,
                    )
                )

    def _get_sale_fiscal_document_pdf(self, order, fiscal_document):
        if self.code != "invoicexpress" or order._name != "sale.order":
            return super()._get_sale_fiscal_document_pdf(order, fiscal_document)
        # The PDF renders asynchronously, so right after finalizing the
        # first answer is almost always a pending 202 — retry briefly
        # instead of posting the issuance note without the attachment.
        for attempt in range(4):
            content, pending = self._request_estimate_pdf(order, fiscal_document)
            if content or not pending:
                return content
            if attempt < 3:
                time.sleep(_PDF_RETRY_DELAY)
        return None

    def _request_estimate_pdf(self, order, fiscal_document):
        """Attempt one PDF download; report pending renderings for retry."""
        _endpoint, remote_id = self._get_invoicexpress_sale_document_identity(
            order, fiscal_document
        )
        try:
            response = self._call(
                order, f"api/pdf/{remote_id}.json", "GET", raise_errors=False
            )
        except UserError as error:
            if not isinstance(error.__cause__, requests.RequestException):
                raise
            return None, False
        # 202 means pending, not an invitation to attach a non-fiscal PDF.
        if response.status_code == 202:
            return None, True
        if response.status_code != 200:
            return None, False
        output = _json_object(response).get("output")
        if not isinstance(output, dict):
            return None, False
        pdf_url = _trusted_invoicexpress_url(output.get("pdfUrl"), allow_s3=True)
        if not pdf_url:
            return None, True
        try:
            pdf = requests.get(pdf_url, timeout=15, allow_redirects=False)
        except requests.RequestException:
            return None, False
        if (
            pdf.status_code == 200
            and isinstance(pdf.content, bytes)
            and pdf.content.startswith(b"%PDF-")
        ):
            return pdf.content, False
        return None, False

    def _get_invoicexpress_sale_document_identity(self, order, fiscal_document):
        """Do not act on a historical ID unless its original account is configured."""
        order.ensure_one()
        order.check_access("read")
        fiscal_document.ensure_one()
        fiscal_document.check_access("read")
        endpoint = ESTIMATE_ENDPOINTS.get(fiscal_document.doc_type)
        remote_id = _numeric_remote_id(fiscal_document.remote_id)
        if (
            fiscal_document.related_ref != order
            or fiscal_document.company_id != order.company_id
            or fiscal_document.provider != self.code
            or fiscal_document.document_kind != "commercial"
            or fiscal_document.state != "done"
            or not endpoint
            or not remote_id
        ):
            raise UserError(
                self.env._(
                    "This is not an active InvoiceXpress document for this order."
                )
            )
        account = fiscal_document.provider_account
        if not account or account == "-":
            raise UserError(
                self.env._(
                    "The original InvoiceXpress account for this document is unknown."
                )
            )
        if account != self._get_config(order)["account_name"].lower():
            raise UserError(
                self.env._(
                    "This document was issued on InvoiceXpress account %(account)s. "
                    "Configure the original account before proceeding.",
                    account=account,
                )
            )
        return endpoint, remote_id

    def _prepare_invoicexpress_estimate(self, order, reference):
        """Build and validate the entire estimate before making provider calls."""
        issue_date = fields.Date.context_today(order)
        estimate = {
            "date": issue_date.strftime(ESTIMATE_DATE_FORMAT),
            "reference": reference,
            **self._invoicexpress_estimate_content(order),
        }
        return issue_date, estimate

    def _invoicexpress_estimate_content(self, order):
        """Validate the order and return the estimate fields identifying it."""
        if order.currency_id.name != "EUR":
            raise UserError(self.env._("InvoiceXpress sales documents require EUR."))
        lines = order.order_line.filtered(lambda line: not line.display_type)
        if not lines:
            raise UserError(
                self.env._("Add a product line before issuing the estimate.")
            )
        items = []
        exemptions = set()
        for line in lines:
            item, exemption = self._prepare_invoicexpress_estimate_item(line)
            items.append(item)
            if exemption:
                exemptions.add(exemption)
        if len(exemptions) > 1:
            raise UserError(
                self.env._(
                    "InvoiceXpress accepts only one VAT exemption reason per document."
                )
            )

        issue_date = fields.Date.context_today(order)
        content = {"items": items}
        if order.validity_date and order.validity_date >= issue_date:
            content["due_date"] = order.validity_date.strftime(ESTIMATE_DATE_FORMAT)
        if exemptions:
            content["tax_exemption"] = exemptions.pop()
        return content

    def _prepare_invoicexpress_estimate_item(self, line):
        """Convert an undiscounted unit to a net price with Odoo's tax engine."""
        quantity, price, discount = line.product_uom_qty, line.price_unit, line.discount
        if (
            not line.product_id
            or not all(map(isfinite, (quantity, price, discount)))
            or quantity <= 0
            or price < 0
            or not 0 <= discount <= 100
        ):
            raise UserError(
                self.env._(
                    "Line %(line)s must have a product, a positive quantity, a "
                    "nonnegative price, and a discount between 0 and 100%%.",
                    line=line.name,
                )
            )
        tax = line.tax_ids
        if (
            len(tax) != 1
            or tax.amount_type != "percent"
            or not isfinite(tax.amount)
            or tax.amount < 0
        ):
            raise UserError(
                self.env._(
                    "Set exactly one nonnegative percentage VAT on line %(line)s.",
                    line=line.name,
                )
            )
        exemption = False
        if tax.amount == 0:
            exemption = tax.l10n_pt_tax_exemption_reason
            if not exemption:
                raise UserError(
                    self.env._(
                        "Set an exemption reason on the zero-rate VAT %(tax)s.",
                        tax=tax.display_name,
                    )
                )

        base_line = line._prepare_base_line_for_taxes_computation(
            price_unit=line.price_unit, quantity=1, discount=0
        )
        self.env["account.tax"]._add_tax_details_in_base_line(
            base_line, line.order_id.company_id, rounding_method="round_globally"
        )
        net_price = base_line["tax_details"]["raw_total_excluded_currency"]
        if not isfinite(net_price) or net_price < 0:
            raise UserError(
                self.env._("Invalid price before VAT on line %(line)s.", line=line.name)
            )
        product = line.product_id
        return {
            "name": (product.default_code or product.display_name)[:60],
            "description": line.name or "",
            "unit_price": net_price,
            "quantity": quantity,
            "discount": discount,
            # Estimates v2 selects a configured provider VAT rate by name.
            "tax": {"name": tax.name},
        }, exemption

    def _invoicexpress_sale_client_vals(self, order):
        """Deterministic client payload shared by hashing and API sync."""
        partner = order.partner_invoice_id.with_company(order.company_id)
        db_identifier = (
            self.env["ir.config_parameter"].sudo().get_str("database.uuid")
            or self.env.cr.dbname
        )
        client = {
            key: value
            for key, value in partner._prepare_invoicexpress_vals().items()
            if key in ESTIMATE_CLIENT_FIELDS
        }
        client["code"] = f"Odoo-{db_identifier}-{partner.id}"
        if not client.get("name"):
            raise UserError(
                self.env._("Set a name on the invoice address before issuing.")
            )
        return client

    def _get_invoicexpress_sale_client(self, order):
        """Use a verified client ID rather than InvoiceXpress's name fallback."""
        partner = order.partner_invoice_id.with_company(order.company_id)
        client = self._invoicexpress_sale_client_vals(order)
        code = client["code"]
        try:
            response = self._call(
                order,
                "clients/find-by-code.json",
                "GET",
                params={"client_code": code},
                raise_errors=False,
            )
            if response.status_code == 404:
                response = self._call(
                    order,
                    "clients.json",
                    "POST",
                    payload={"client": client},
                    raise_errors=False,
                )
        except UserError as error:
            if not isinstance(error.__cause__, requests.RequestException):
                raise
            response = None
        if response is not None and response.status_code in (200, 201):
            remote = _json_object(response).get("client")
            if isinstance(remote, dict) and _is_matching_client(
                client, remote, partner.country_id.code
            ):
                try:
                    client_id = int(_numeric_remote_id(remote.get("id")))
                except ValueError:
                    client_id = 0
                if client_id:
                    return client_id
        raise UserError(
            self.env._(
                "InvoiceXpress client %(code)s could not be verified against the "
                "invoice address. Check the client code and fiscal ID (or name if "
                "there is no fiscal ID) before retrying. No estimate was created.",
                code=code,
            )
        )

    def _request_invoicexpress_estimate(self, order, path, method, payload=None):
        """Read an estimate response without exposing raw API errors or retrying."""
        try:
            response = self._call(
                order, path, method, payload=payload, raise_errors=False
            )
        except UserError as error:
            # The shared client chains transport errors to the original request failure.
            if not isinstance(error.__cause__, requests.RequestException):
                raise
            # The exception text can embed the request URL, including
            # the API key: log only the exception type.
            _logger.warning(
                "InvoiceXpress estimate %s %s failed: transport error (%s)",
                method,
                path,
                type(error.__cause__).__name__,
            )
            return {}
        if response.status_code not in (200, 201):
            _logger.warning(
                "InvoiceXpress estimate %s %s returned HTTP %s",
                method,
                path,
                response.status_code,
            )
            return {}
        estimate = _json_object(response).get(_estimate_root_key_from_path(path))
        if not isinstance(estimate, dict):
            _logger.warning(
                "InvoiceXpress estimate %s %s returned an unreadable body",
                method,
                path,
            )
            return {}
        return estimate

    def _check_invoicexpress_draft_total(self, order, remote_id, total):
        """Stop before certification if the provider's draft total cannot be matched."""
        matches_total, actual = self._compare_invoicexpress_total(order, total)
        if matches_total:
            return
        if actual is None:
            actual = self.env._("missing or invalid")
        raise UserError(
            self.env._(
                "InvoiceXpress draft %(id)s was not finalized because its total "
                "could not be matched to the Odoo total. Expected: %(expected)s "
                "%(currency)s; InvoiceXpress reported: %(actual)s. "
                "Reconcile this draft in InvoiceXpress; Odoo will not post it again.",
                id=remote_id,
                expected=order.amount_total,
                currency=order.currency_id.name,
                actual=actual,
            )
        )

    def _compare_invoicexpress_total(self, order, total):
        """Compare a documented JSON number using the order's currency precision."""
        try:
            if type(total) in (int, float) and isfinite(total):
                comparison = order.currency_id.compare_amounts(
                    total, order.amount_total
                )
                return comparison == 0, total
        except OverflowError:
            return False, None
        return False, None

    def _invoicexpress_issuance_error(self, reference, provider_account, remote_id):
        """Give operators a safe identifier to reconcile a possibly saved estimate."""
        return UserError(
            self.env._(
                "InvoiceXpress issuance could not be confirmed. Reconcile reference "
                "%(reference)s (estimate ID: %(id)s) in InvoiceXpress account "
                "%(account)s. Check InvoiceXpress before issuing again.",
                reference=reference,
                id=remote_id or self.env._("unknown"),
                account=provider_account,
            )
        )


def _is_matching_client(local, remote, country_code):
    if remote.get("code") != local["code"]:
        return False
    local_vat, remote_vat = local.get("fiscal_id"), remote.get("fiscal_id")
    if any(
        value is not None and value is not False and not isinstance(value, str)
        for value in (local_vat, remote_vat)
    ):
        return False
    local_vat = "".join((local_vat or "").split())
    remote_vat = "".join((remote_vat or "").split())
    if country_code == "PT" or re.fullmatch(r"PT[0-9]{9}", local_vat, re.IGNORECASE):
        local_vat = re.sub(r"^PT(?=[0-9]{9}$)", "", local_vat, flags=re.IGNORECASE)
        remote_vat = re.sub(r"^PT(?=[0-9]{9}$)", "", remote_vat, flags=re.IGNORECASE)
    return local_vat == remote_vat and (
        bool(local_vat) or remote.get("name") == local["name"]
    )


def _estimate_root_key(endpoint):
    """The JSON root key an estimate endpoint expects: quote, proforma, ..."""
    return endpoint[:-1]


def _estimate_root_key_from_path(path):
    # Estimate paths are "{endpoint}.json" or "{endpoint}/{id}/...".
    endpoint = path.split("/", 1)[0].split(".", 1)[0]
    return _estimate_root_key(endpoint)


def _numeric_remote_id(value):
    if type(value) is int:
        value = str(value)
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value):
        return value
    return False


def _is_canceled_estimate(estimate, remote_id):
    return (
        estimate.get("status") == "canceled"
        and _numeric_remote_id(estimate.get("id")) == remote_id
    )


def _json_object(response):
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _trusted_invoicexpress_url(value, *, allow_s3=False):
    if not isinstance(value, str) or re.search(r"[\s\x00-\x1f\x7f\\]", value):
        return False
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        if (
            url.scheme != "https"
            or url.username is not None
            or url.password is not None
            or url.port not in (None, 443)
            or not re.fullmatch(r"[a-z0-9.-]+", host)
        ):
            return False
    except ValueError:
        return False
    if any(key.lower() == "api_key" for key, _ in parse_qsl(url.query)):
        return False
    if host == "invoicexpress.com" or host.endswith(".invoicexpress.com"):
        return value
    if allow_s3 and S3_HOST.fullmatch(host):
        return value
    return False
