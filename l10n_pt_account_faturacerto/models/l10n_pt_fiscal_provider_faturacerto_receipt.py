# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
# Reference: https://faturacerto.pt/documentacao/api (OpenAPI 3.1)


import hashlib
import json
import logging
from decimal import ROUND_HALF_UP, Decimal

from odoo import exceptions, fields, models

_logger = logging.getLogger(__name__)

# Odoo payment method codes mapped to the SAF-T PaymentMechanism
# vocabulary of POST /recibos. ``manual`` has no fixed meaning, so it
# resolves by journal type below; unknown codes fall back the same way.
_RECEIPT_MECHANISM_BY_METHOD = {
    "check_printing": "cheque",
    "pdc": "cheque",
    "electronic": "gateway",
}


# pylint: disable=consider-merging-classes-inherited
class L10nPtFiscalProviderFaturacerto(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    @staticmethod
    def _remote_document_base(document):
        """API collection serving the document: payments receipt through
        ``/recibos``, deliveries' transport documents through ``/guias``,
        invoices and credit notes through ``/documentos``."""
        return {
            "account.payment": "recibos",
            "stock.picking": "guias",
        }.get(document._name, "documentos")

    # -- Receipts (RG) -------------------------------------------------------

    def _create_receipt(self, payment):
        """Issue the RG receipt liquidating the payment's reconciled
        fiscal documents through ``POST /recibos``."""
        payment.ensure_one()
        if payment.l10n_pt_doc_id:
            return
        lines = payment._l10n_pt_receipt_lines()
        if not lines:
            # ``action_post`` reaches here before any reconciliation
            # exists; the receipt is issued later by the partial
            # reconcile hook once the settled documents are known.
            return
        if payment.state not in ("paid", "reconciled"):
            raise exceptions.UserError(
                self.env._("Post the payment before issuing the receipt.")
            )
        if payment.currency_id.name != "EUR":
            raise exceptions.UserError(
                self.env._("FaturaCerto receipts must be issued in EUR.")
            )
        journal = payment._l10n_pt_fiscal_journal()
        if not self._is_available(journal):
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto is not configured for journal %(journal)s: "
                    "set the API key and environment on the company.",
                    journal=journal.display_name,
                )
            )
        entries = []
        for move in sorted(lines, key=lambda m: (m.date, m.id)):
            try:
                remote_id = int(move.l10n_pt_doc_id)
            except (TypeError, ValueError):
                remote_id = 0
            if remote_id <= 0:
                raise exceptions.UserError(
                    self.env._(
                        "The FaturaCerto document identifier on %(doc)s is invalid.",
                        doc=move.display_name,
                    )
                )
            cents = int(
                (Decimal(str(lines[move])) * 100).quantize(
                    Decimal(1), rounding=ROUND_HALF_UP
                )
            )
            if cents > 0:
                entries.append({"id": remote_id, "valor_centimos": cents})
        if not entries:
            raise exceptions.UserError(
                self.env._(
                    "The payment %(payment)s applies no amount to the "
                    "invoices it settles; there is nothing to receipt.",
                    payment=payment.display_name,
                )
            )
        payload = self._prepare_receipt(payment, entries)
        # Same idempotency contract as POST /documentos:
        # referencia_externa fingerprints the payload so an identical
        # retry replays the issued receipt (200) and changed data gets
        # a new reference.
        fingerprint = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:16]
        seed = self.env["ir.config_parameter"].sudo().get_str("database.uuid")
        if not seed:
            raise exceptions.UserError(
                self.env._(
                    "Cannot issue the FaturaCerto receipt: the database has "
                    "no stable identifier for idempotent issuance."
                )
            )
        tx_id = hashlib.sha256(f"{seed}:{payment.id}".encode()).hexdigest()[:16]
        payload["referencia_externa"] = f"ODOO-{tx_id}-{fingerprint}"
        company = payment.company_id
        environment = self._document_environment(payment)
        result = self._request(
            company,
            environment,
            "POST",
            "recibos",
            payload=payload,
            expected_status=(201, 200),
            empresa_in_body=True,
            confirm_retry=True,
        )
        remote_id, number = self._check_remote_receipt(
            payment, result, sum(entry["valor_centimos"] for entry in entries)
        )
        payment._l10n_pt_store_document(remote_id, number)
        self._register_receipt_document(payment, result, environment, payload)

    def _prepare_receipt(self, payment, entries):
        """Build the POST /recibos body (without referencia_externa).

        ``entries`` are ``{"id": remote document id, "valor_centimos":
        applied amount}`` pairs ordered by document date. A single
        invoice uses ``documento_id``; several need the multi-invoice
        ``documentos`` contract, which the empresa must have enabled
        (``recibo_varias_faturas``) — the API rejects it otherwise.
        """
        vals = {
            "serie_id": self._resolve_series(payment, "RG", on_date=payment.date),
            "metodo": self._receipt_mechanism(payment),
            "data_pagamento": fields.Date.to_string(payment.date),
        }
        if len(entries) == 1:
            vals["documento_id"] = entries[0]["id"]
            vals["valor_centimos"] = entries[0]["valor_centimos"]
        else:
            vals["documentos"] = entries
        return vals

    @staticmethod
    def _receipt_mechanism(payment):
        """Map the Odoo payment method to the SAF-T mechanism."""
        code = payment.payment_method_line_id.payment_method_id.code
        mechanism = _RECEIPT_MECHANISM_BY_METHOD.get(code)
        if mechanism:
            return mechanism
        return "numerario" if payment.journal_id.type == "cash" else "transferencia"

    def _check_remote_receipt(self, payment, result, expected_cents):
        mismatch = exceptions.UserError(
            self.env._(
                "FaturaCerto receipt %(remote)s does not match payment "
                "%(payment)s; reconcile it in FaturaCerto before "
                "retrying.",
                remote=(result.get("data") or {}).get("id")
                if isinstance(result, dict)
                else "?",
                payment=payment.display_name,
            )
        )
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, dict):
            raise mismatch
        remote_id = data.get("id")
        if not isinstance(remote_id, int) or remote_id <= 0:
            raise mismatch
        number = data.get("numero_completo")
        if not isinstance(number, str) or not number.strip():
            raise mismatch
        if data.get("estado") != "emitido":
            raise mismatch
        # The API may echo a date or a full datetime; compare the date
        # part only so an ISO timestamp does not false-positive.
        remote_date = data.get("data_pagamento")
        if remote_date is not None and str(remote_date)[:10] != fields.Date.to_string(
            payment.date
        ):
            raise mismatch
        # Idempotent replays may return the reduced ReciboResumo, which
        # carries no amounts; a full Recibo must echo the total.
        if "valor_centimos" in data and data.get("valor_centimos") != expected_cents:
            raise mismatch
        return remote_id, number.strip()

    def _register_receipt_document(self, payment, result, environment, payload):
        """Store the issued receipt in the fiscal registry."""
        data = result.get("data") if isinstance(result, dict) else {}
        remote_id = data.get("id")
        if not remote_id:
            return
        number = data.get("numero_completo") or ""
        links = data.get("links")
        links = links if isinstance(links, dict) else {}
        # The receipt covers the reconciled amounts, which can differ
        # from payment.amount on partial or write-off payments.
        if "documentos" in payload:
            cents = sum(
                entry.get("valor_centimos", 0) for entry in payload["documentos"]
            )
        else:
            cents = payload.get("valor_centimos", 0)
        vals = {
            "provider": self.code,
            "company_id": payment.company_id.id,
            "doc_type": "RG",
            "document_kind": "receipt",
            "remote_id": str(remote_id),
            "name": number or False,
            "atcud": data.get("atcud") or False,
            "date": payment.date,
            "currency_id": payment.currency_id.id,
            "amount_total": cents / 100,
            "environment": environment,
            "referencia_externa": payload.get("referencia_externa"),
            "preview_url": links.get("pdf") or False,
        }
        try:
            attachment = payment._l10n_pt_ensure_document_pdf()
        except Exception:
            _logger.info(
                "FaturaCerto receipt %s PDF unavailable",
                remote_id,
                exc_info=True,
            )
            attachment = None
        if attachment:
            vals["pdf_attachment_id"] = attachment.id
        try:
            self.env["l10n_pt.fiscal.document"].sudo()._register_document(
                vals, source=payment
            )
        except Exception:
            # The remote receipt is already issued; a registry failure
            # must not roll the reconciliation back and wedge every
            # retry. The payment still carries the provider identity.
            _logger.exception(
                "FaturaCerto receipt %s could not be registered in the fiscal registry",
                remote_id,
            )
