# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
# Reference: https://faturacerto.pt/documentacao/api (OpenAPI 3.1)


import logging

import requests

from odoo import exceptions, fields, models

_logger = logging.getLogger(__name__)

BASE_URLS = {
    "sandbox": "https://sandbox.faturacerto.pt/api/v1",
    "production": "https://faturacerto.pt/api/v1",
}
# FT invoices, FR invoice-receipts (paid at issuance), NC credit
# notes, ND debit notes and RG payment receipts; the serie_id
# determines the remote document type.
ISSUED_DOC_TYPES = ("FT", "FR", "NC", "ND", "RG")
# POST endpoints where a 409 means "system time before last document":
# the API documents a single retry with confirmar_hora_sistema.
CONFIRM_409_PATHS = {"documentos", "recibos", "guias"}


def _archive_faturacerto_providers(records):
    # Provider rows are kept for history; uninstalling the adapter
    # archives them so journals stop offering a dead provider.
    records.sudo().write({"active": False})


# pylint: disable=consider-merging-classes-inherited
class L10nPtFiscalProviderFaturacerto(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    code = fields.Selection(
        selection_add=[("faturacerto", "FaturaCerto")],
        ondelete={"faturacerto": _archive_faturacerto_providers},
    )

    # -- l10n_pt.fiscal.provider contract ------------------------------------

    def _is_available(self, journal):
        if self.code != "faturacerto":
            return super()._is_available(journal)
        # ``journal`` is the fiscal configuration record: an
        # ``account.journal`` today; stock operation types carry no
        # FaturaCerto configuration yet, so they stay unavailable.
        if journal._name != "account.journal":
            return False
        company = journal.company_id.sudo()
        return bool(
            journal.type in ("sale", "bank")
            and journal.country_code == "PT"
            and company.l10n_pt_faturacerto_api_key
        )

    def _get_document_type(self, document):
        if self.code != "faturacerto":
            return super()._get_document_type(document)
        if document._name == "account.payment":
            # Receipts (RG) liquidate money received; outbound payments
            # carry no fiscal document.
            return "RG" if document.payment_type == "inbound" else False
        if document._name != "account.move":
            return False
        # A debit note is always an ND rectificativo; checking the link
        # before the series pick keeps a stray typed pick from issuing
        # it as a plain invoice. Only customer invoices can be debited;
        # vendor debit notes are not fiscal documents here.
        if (
            "debit_origin_id" in document._fields
            and document.debit_origin_id
            and document.move_type == "out_invoice"
        ):
            return "ND"
        # A typed series pick decides the remote document type — the
        # serie_id determines it, so an FR series turns the invoice
        # into an invoice-receipt. Untyped (global) series keep the
        # derived type.
        if "l10n_pt_doc_series_id" in document._fields:
            series = document.l10n_pt_doc_series_id
            if series and series.provider_id in self and series.doc_type:
                return series.doc_type
        return self._account_move_doc_types.get(document.move_type, False)

    @staticmethod
    def _document_environment(document):
        # The fiscal registry row snapshots the environment at issuance;
        # before it exists (payload build, first issuance) the company
        # setting applies.
        fiscal_document = document._l10n_pt_latest_fiscal_document()
        return (
            fiscal_document.environment
            or document.company_id.l10n_pt_faturacerto_environment
        )

    def _sync_pdf_iban(self):
        """Push the configured PDF IBAN to the FaturaCerto empresa.

        ``pdf_iban`` is empresa-level PDF appearance (printed for
        payment on FT and ND) and only writable through the partner
        endpoint ``PATCH /parceiro/empresas/{id}`` — a company token
        cannot change it, so a missing Company ID means the IBAN must
        be set in the FaturaCerto portal instead.
        """
        self.ensure_one()
        company = self.env.company
        if self.code != "faturacerto":
            return
        empresa_id = company.sudo().l10n_pt_faturacerto_empresa_id
        if not empresa_id:
            raise exceptions.UserError(
                self.env._(
                    "Pushing the PDF IBAN to FaturaCerto requires a "
                    "white-label partner token: set the FaturaCerto "
                    "Company ID on %(company)s. With a company token, "
                    "configure the IBAN in the FaturaCerto portal.",
                    company=company.display_name,
                )
            )
        iban = "".join((company.sudo().l10n_pt_faturacerto_pdf_iban or "").split())
        self._request(
            company,
            company.l10n_pt_faturacerto_environment,
            "PATCH",
            f"parceiro/empresas/{empresa_id}",
            payload={"pdf_iban": iban or None},
        )

    def _request(
        self,
        company,
        environment,
        method,
        path,
        *,
        params=None,
        payload=None,
        expected_status=200,
        pdf=False,
        empresa_in_body=False,
        confirm_retry=False,
    ):
        base = BASE_URLS.get(environment)
        if not base:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto environment %(env)s on company "
                    "%(company)s is invalid.",
                    env=environment,
                    company=company.display_name,
                )
            )
        key = company.sudo().l10n_pt_faturacerto_api_key
        if not key:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto API key is not configured on company %(company)s.",
                    company=company.display_name,
                )
            )
        params = dict(params or {})
        payload = dict(payload) if payload is not None else None
        empresa_id = company.sudo().l10n_pt_faturacerto_empresa_id
        if empresa_id:
            if empresa_in_body and payload is not None:
                payload["empresa_id"] = empresa_id
            else:
                params["empresa_id"] = empresa_id
        headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/pdf" if pdf else "application/json",
        }
        url = f"{base}/{path}"
        log_requests = company.sudo().l10n_pt_faturacerto_log_requests
        if log_requests:
            _logger.info(
                "FaturaCerto %s %s params=%s payload=%s",
                method,
                url,
                params,
                payload,
            )
        try:
            response = requests.request(
                method,
                url,
                headers=headers,
                params=params,
                json=payload,
                timeout=(5, 30),
                allow_redirects=False,
            )
        except requests.RequestException as error:
            if log_requests:
                _logger.info("FaturaCerto %s %s failed: %s", method, url, error)
            if method == "POST":
                raise exceptions.UserError(
                    self.env._(
                        "FaturaCerto could not be reached while issuing "
                        "the document; it may already exist. Check "
                        "FaturaCerto before retrying."
                    )
                ) from None
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto service could not be reached. Try again later."
                )
            ) from None
        if (
            confirm_retry
            and response.status_code == 409
            and payload is not None
            and path.split("/")[0] in CONFIRM_409_PATHS
        ):
            payload["confirmar_hora_sistema"] = True
            return self._request(
                company,
                environment,
                method,
                path,
                params=params,
                payload=payload,
                expected_status=expected_status,
                pdf=pdf,
                empresa_in_body=empresa_in_body,
            )
        if log_requests:
            if pdf:
                detail = f"<{len(response.content)} bytes PDF>"
            else:
                detail = response.content[:4000].decode("utf-8", "replace")
            _logger.info(
                "FaturaCerto %s %s -> HTTP %s %s",
                method,
                url,
                response.status_code,
                detail,
            )
        allowed = (
            expected_status
            if isinstance(expected_status, tuple)
            else (expected_status,)
        )
        if response.status_code not in allowed:
            raise exceptions.UserError(
                self._request_error_message(method, path, response)
            )
        if pdf:
            return response.content
        try:
            return response.json()
        except ValueError:
            if method == "POST":
                raise exceptions.UserError(
                    self.env._(
                        "FaturaCerto returned an unreadable response "
                        "while issuing the document; it may already "
                        "exist. Check FaturaCerto before retrying."
                    )
                ) from None
            raise exceptions.UserError(
                self.env._("FaturaCerto returned an unexpected response.")
            ) from None

    def _request_error_message(self, method, path, response):
        status_code = response.status_code
        if status_code in (401, 403):
            return self.env._(
                "FaturaCerto rejected the request (HTTP %(status)s); "
                "check the API key, the environment and the company "
                "permissions.",
                status=status_code,
            )
        detail = ""
        try:
            body = response.json()
            if isinstance(body, dict):
                detail = body.get("message") or ""
                errors = body.get("errors")
                if isinstance(errors, dict) and errors:
                    flat = "; ".join(
                        f"{key}: {', '.join(str(v) for v in values)}"
                        for key, values in errors.items()
                        if isinstance(values, list)
                    )
                    detail = f"{detail} {flat}".strip()
        except ValueError:
            _logger.debug(
                "FaturaCerto error body is not JSON: %r",
                getattr(response, "text", ""),
            )
        if method == "POST" and path.split("/")[0] in CONFIRM_409_PATHS:
            return self.env._(
                "FaturaCerto did not confirm the document (HTTP "
                "%(status)s)%(detail)s. The document may already "
                "exist in FaturaCerto; reconcile it there before "
                "retrying.",
                status=status_code,
                detail=f": {detail}" if detail else "",
            )
        if status_code == 422 and detail:
            return self.env._(
                "FaturaCerto rejected the request (HTTP %(status)s): %(detail)s",
                status=status_code,
                detail=detail,
            )
        return self.env._(
            "The FaturaCerto request failed (HTTP %(status)s).",
            status=status_code,
        )
