# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
# Reference: https://faturacerto.pt/documentacao/api (OpenAPI 3.1)


import hashlib
import json
import logging
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from odoo import exceptions, fields, models

from .l10n_pt_fiscal_provider_faturacerto import ISSUED_DOC_TYPES

_logger = logging.getLogger(__name__)

CONSUMER_FISCAL_ID = "999999990"
VALID_TAX_RATES = {
    "0.00",
    "4.00",
    "6.00",
    "9.00",
    "12.00",
    "13.00",
    "16.00",
    "22.00",
    "23.00",
}
# Free-text invoice lines are issued on a dedicated catalog article:
# the API has no text lines, so the text goes into ``descricao``.
# Section headers are wrapped in asterisks to read as comments.
TEXT_ARTICLE_REFERENCE = "_TEXTO_"
TEXT_LINE_TYPES = ("line_note", "line_section", "line_subsection")
# AT exemption codes the FaturaCerto API does not accept on new
# documents; l10n_pt_account_vat offers the full table.
UNSUPPORTED_EXEMPTION_CODES = {"M15", "M25"}


# pylint: disable=consider-merging-classes-inherited
class L10nPtFiscalProviderFaturacerto(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    def _create_fiscal_document(self, document):
        if self.code != "faturacerto":
            return super()._create_fiscal_document(document)
        document.ensure_one()
        document.check_access("write")
        if document.l10n_pt_doc_provider_id.code != "faturacerto":
            raise exceptions.UserError(
                self.env._(
                    "The document %(doc)s is not assigned to the FaturaCerto provider.",
                    doc=document.display_name,
                )
            )
        if document._name == "account.payment":
            return self._create_receipt(document)
        if document.state != "posted":
            raise exceptions.UserError(
                self.env._("Post the invoice before issuing the FaturaCerto document.")
            )
        if document.l10n_pt_doc_id:
            return
        self._check_document_before_issue(document)
        payload = self._prepare_document(document)
        # referencia_externa fingerprints the payload: an identical retry
        # replays the issued document (200), changed data gets a new
        # reference and can never silently adopt a previous document.
        fingerprint = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:16]
        seed = self.env["ir.config_parameter"].sudo().get_str("database.uuid")
        if not seed:
            raise exceptions.UserError(
                self.env._(
                    "Cannot issue the FaturaCerto document: the database has "
                    "no stable identifier for idempotent issuance."
                )
            )
        tx_id = hashlib.sha256(f"{seed}:{document.id}".encode()).hexdigest()[:16]
        payload["referencia_externa"] = f"ODOO-{tx_id}-{fingerprint}"
        company = document.company_id
        environment = self._document_environment(document)
        result = self._request(
            company,
            environment,
            "POST",
            "documentos",
            payload=payload,
            expected_status=(201, 200),
            empresa_in_body=True,
            confirm_retry=True,
        )
        remote_id, number = self._check_remote_result(document, result)
        document._l10n_pt_store_document(remote_id, number)
        self._store_line_ids(document, result)
        self._register_invoice_document(document, result, environment, payload)

    def _register_invoice_document(self, document, result, environment, payload):
        """Store the issued invoice document in the fiscal registry.

        Every provider-issued invoice/credit note gets a
        ``document_kind = "invoice"`` row in the fiscal registry.
        """
        data = result.get("data") if isinstance(result, dict) else {}
        remote_id = data.get("id")
        if not remote_id:
            return
        number = data.get("numero_completo") or ""
        links = data.get("links")
        links = links if isinstance(links, dict) else {}
        vals = {
            "provider": self.code,
            "company_id": document.company_id.id,
            "doc_type": data.get("tipo_documento") or self._get_document_type(document),
            "document_kind": "invoice",
            "remote_id": str(remote_id),
            "name": number or False,
            "atcud": data.get("atcud") or False,
            "date": document.invoice_date or document.date,
            "currency_id": document.currency_id.id,
            "amount_total": self._cents_to_amount(data.get("total_centimos")),
            "environment": environment,
            "referencia_externa": payload.get("referencia_externa"),
            "preview_url": links.get("pdf") or False,
        }
        try:
            # Reuse the move's cached PDF attachment — the registry
            # links it instead of duplicating the bytes.
            attachment = document._l10n_pt_ensure_document_pdf()
        except Exception:
            _logger.info(
                "FaturaCerto document %s PDF unavailable",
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
            # The move still carries the provider identity, so print,
            # send and cancel keep working; only the audit row is lost.
            _logger.exception(
                "FaturaCerto document %s could not be registered "
                "in the fiscal registry",
                remote_id,
            )

    @staticmethod
    def _cents_to_amount(value):
        try:
            return float(value) / 100
        except (TypeError, ValueError):
            return 0.0

    def _cancel_fiscal_document(self, document):
        if self.code != "faturacerto":
            return super()._cancel_fiscal_document(document)
        document.ensure_one()
        document.check_access("write")
        if (
            document.l10n_pt_doc_provider_id.code != "faturacerto"
            or not document.l10n_pt_doc_id
        ):
            return
        remote_id = document.l10n_pt_doc_id
        if not str(remote_id).isdigit() or int(remote_id) <= 0:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto document identifier on %(doc)s is invalid.",
                    doc=document.display_name,
                )
            )
        base = self._remote_document_base(document)
        environment = self._document_environment(document)
        # Idempotent: a document already annulled remotely counts as voided,
        # so a retried batch cancel does not fail on it.
        detail = self._request(
            document.company_id, environment, "GET", f"{base}/{remote_id}"
        )
        data = detail.get("data") if isinstance(detail, dict) else None
        if isinstance(data, dict) and data.get("estado") == "anulado":
            self._cancel_fiscal_document_record(document)
            return
        # The API refuses to annul paid or already-rectified documents
        # (422); that error propagates and blocks the local cancel.
        # The API requires a motivo (max 50 chars, recorded in the SAF-T);
        # the cancel wizard supplies it via context, other callers get
        # the generic fallback.
        motivo = (
            self.env.context.get("l10n_pt_doc_cancel_reason") or "Anulado no Odoo"
        ).strip()
        if len(motivo) > 50:
            raise exceptions.UserError(
                self.env._(
                    "The cancellation reason is longer than 50 characters; "
                    "shorten it before cancelling %(doc)s.",
                    doc=document.display_name,
                )
            )
        self._request(
            document.company_id,
            environment,
            "POST",
            f"{base}/{remote_id}/anular",
            payload={"motivo": motivo},
            expected_status=200,
        )
        self._cancel_fiscal_document_record(document)

    def _get_fiscal_document_pdf(self, document):
        if self.code != "faturacerto":
            return super()._get_fiscal_document_pdf(document)
        document.ensure_one()
        document.check_access("read")
        if document.l10n_pt_doc_provider_id.code != "faturacerto":
            raise exceptions.UserError(
                self.env._(
                    "The document %(doc)s is not a FaturaCerto document.",
                    doc=document.display_name,
                )
            )
        remote_id = document.l10n_pt_doc_id
        if not str(remote_id or "").isdigit() or int(remote_id) <= 0:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto document identifier on %(doc)s is invalid.",
                    doc=document.display_name,
                )
            )
        environment = self._document_environment(document)
        content = self._request(
            document.company_id,
            environment,
            "GET",
            f"{self._remote_document_base(document)}/{remote_id}/pdf",
            pdf=True,
        )
        if not (isinstance(content, bytes) and content.startswith(b"%PDF-")):
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto document PDF is unavailable. Try again later."
                )
            )
        return content

    # -- Validation ---------------------------------------------------------

    def _check_document_before_issue(self, document):
        """Reject unsupported documents and missing configuration.

        Called before posting (through ``account.move._post``) and again
        inside ``_create_fiscal_document`` so both paths enforce the same rules.
        """
        if self.code != "faturacerto":
            return super()._check_document_before_issue(document)
        document.ensure_one()
        document_type = self._get_document_type(document)
        if document_type not in ISSUED_DOC_TYPES:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto issues only FT/FR invoices and NC/ND "
                    "rectificativos through this integration; other "
                    "document types are not supported."
                )
            )
        if document.invoice_cash_rounding_id:
            raise exceptions.UserError(
                self.env._("FaturaCerto invoices cannot use cash rounding.")
            )
        journal = document.journal_id
        if journal.l10n_pt_doc_provider_id.code != "faturacerto":
            raise exceptions.UserError(
                self.env._(
                    "The journal %(journal)s is not assigned to the "
                    "FaturaCerto provider.",
                    journal=journal.display_name,
                )
            )
        if not self._is_available(journal):
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto is not configured for journal %(journal)s: "
                    "set the API key and environment on the company.",
                    journal=journal.display_name,
                )
            )
        environment = self._document_environment(document)
        if environment == "production" and self.env[
            "ir.config_parameter"
        ].sudo().get_bool("database.is_neutralized"):
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto production mode is not allowed on a "
                    "neutralized database; use the sandbox or a real database."
                )
            )
        if document_type in ("NC", "ND"):
            self._check_rectificativo(document, document_type)
        for line in self._prepare_document_lines(document):
            self._line_description(line)
            # FaturaCerto lines require quantidade > 0 and
            # preco_unitario_centimos >= 0: negative lines (e.g. a
            # down-payment deduction) cannot be issued.
            if document_type in ("NC", "ND"):
                bad_quantity = f"{abs(line.quantity):.3f}" == "0.000"
            else:
                bad_quantity = line.quantity <= 0 or f"{line.quantity:.3f}" == "0.000"
            if bad_quantity:
                raise exceptions.UserError(
                    self.env._(
                        "Invoice line %(line)s has no positive quantity; "
                        "FaturaCerto cannot issue it.",
                        line=line.display_name,
                    )
                )
            if self._line_price_cents(line) < 0:
                raise exceptions.UserError(
                    self.env._(
                        "Invoice line %(line)s has a negative price; "
                        "FaturaCerto documents cannot contain negative "
                        "lines.",
                        line=line.display_name,
                    )
                )

    def _check_rectificativo(self, document, document_type):
        """Shared pre-issue checks for NC and ND rectificativos."""
        if document_type == "NC":
            document._l10n_pt_check_credit_document()
            kind = self.env._("credit notes")
        else:
            document._l10n_pt_check_debit_document()
            kind = self.env._("debit notes")
        reason = document._l10n_pt_credit_reason()
        if not reason:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto %(kind)s require a reason; set the "
                    "Reference on %(doc)s.",
                    kind=kind,
                    doc=document.display_name,
                )
            )
        if len(reason) > 50:
            raise exceptions.UserError(
                self.env._(
                    "The %(kind)s reason on %(doc)s is longer "
                    "than 50 characters; shorten the Reference before posting.",
                    kind=kind,
                    doc=document.display_name,
                )
            )

    # -- Payload ------------------------------------------------------------

    def _prepare_document(self, document):
        """Build the POST /documentos body (without referencia_externa)."""
        document.ensure_one()
        document_type = self._get_document_type(document)
        journal = document.journal_id
        vals = {
            "serie_id": self._resolve_series(document, document_type),
            "data_emissao": fields.Date.to_string(document.invoice_date),
        }
        if document.invoice_date_due:
            vals["data_vencimento"] = fields.Date.to_string(document.invoice_date_due)
        empresa_id = journal.company_id.sudo().l10n_pt_faturacerto_empresa_id
        if empresa_id:
            vals["empresa_id"] = empresa_id
        cliente_id = self._prepare_document_client(document)
        if cliente_id:
            vals["cliente_id"] = cliente_id
        if document_type in ("NC", "ND"):
            original = (
                document.reversed_entry_id
                if document_type == "NC"
                else document.debit_origin_id
            )
            vals["documento_referenciado_id"] = int(original.l10n_pt_doc_id)
            vals["motivo"] = document._l10n_pt_credit_reason()
            vals["linhas"] = self._prepare_rectificativo_lines(document, original)
        else:
            articles = {}
            issue_lines = self._document_issue_lines(document, document_type)
            product_lines = [
                line for line in issue_lines if line.display_type == "product"
            ]
            if not product_lines:
                raise exceptions.UserError(
                    self.env._(
                        "Invoice %(doc)s has no product lines; FaturaCerto "
                        "cannot issue a document with only text lines.",
                        doc=document.display_name,
                    )
                )
            # Text lines interleave with product lines in document
            # order; they ride the dummy article at zero price.
            text_artigo_id = None
            tax_line = product_lines[0]
            items = []
            for line in issue_lines:
                if line.display_type == "product":
                    items.append(self._prepare_document_line(line, articles))
                else:
                    if text_artigo_id is None:
                        text_artigo_id = self._resolve_text_artigo(
                            articles, document, tax_line
                        )
                    items.append(
                        self._prepare_text_line(line, text_artigo_id, tax_line)
                    )
            vals["linhas"] = items
        currency = document.currency_id
        if currency.name != "EUR":
            vals["moeda"] = currency.name
            vals["taxa_cambio"] = self._document_exchange_rate(document)
        return vals

    def _document_exchange_rate(self, document):
        """EUR per unit of the document currency, at the invoice date.

        FaturaCerto converts the document amounts to EUR with
        ``taxa_cambio`` at issuance, so the rate must come from the
        same date Odoo uses for the move's currency conversion.
        """
        document.ensure_one()
        rate = document.currency_id._convert(
            1.0,
            self.env.ref("base.EUR"),
            document.company_id,
            document.invoice_date or fields.Date.today(),
            round=False,
        )
        rate = round(rate, 6)
        if not 0.000001 <= rate <= 999999.999999:
            raise exceptions.UserError(
                self.env._(
                    "The exchange rate for %(currency)s on %(doc)s is "
                    "out of the range FaturaCerto accepts.",
                    currency=document.currency_id.name,
                    doc=document.display_name,
                )
            )
        return rate

    def _document_issue_lines(self, document, document_type):
        """Return the invoice lines that appear in ``linhas``, in order.

        Product documents carry product lines plus non-empty text
        lines; rectificativos only carry the referenced product lines.
        """
        if document_type in ("NC", "ND"):
            return self._prepare_document_lines(document)
        lines = self.env["account.move.line"]
        # invoice_line_ids is unordered (comodel _order); the document
        # sequence is what the user sees on the invoice.
        for line in document.invoice_line_ids.sorted(
            key=lambda line: (line.sequence, line.id)
        ):
            if line.display_type == "product":
                lines |= line
            elif line.display_type in TEXT_LINE_TYPES:
                if (line.name or "").strip():
                    lines |= line
            else:
                raise exceptions.UserError(
                    self.env._(
                        "Invoice line %(line)s has an unsupported type for "
                        "FaturaCerto; only products, sections and notes are "
                        "supported.",
                        line=line.display_name,
                    )
                )
        return lines

    def _prepare_document_lines(self, document):
        lines = []
        for line in document.invoice_line_ids.sorted(
            key=lambda line: (line.sequence, line.id)
        ):
            if line.display_type == "product":
                lines.append(line)
            elif line.display_type in TEXT_LINE_TYPES:
                # Text lines are issued separately on the dummy article.
                continue
            else:
                raise exceptions.UserError(
                    self.env._(
                        "Invoice line %(line)s has an unsupported type for "
                        "FaturaCerto; only products, sections and notes are "
                        "supported.",
                        line=line.display_name,
                    )
                )
        if not lines:
            raise exceptions.UserError(
                self.env._("The invoice has no products to issue in FaturaCerto.")
            )
        return lines

    def _prepare_document_line(self, line, articles):
        item = {
            "artigo_id": self._resolve_artigo(line, articles),
            "descricao": self._line_description(line),
            "quantidade": f"{line.quantity:.3f}",
            "preco_unitario_centimos": self._line_price_cents(line),
            "taxa_iva": self._line_tax_rate(line),
        }
        motivo = self._line_exemption_code(line)
        if motivo:
            item["motivo_isencao"] = motivo
        if line.discount:
            item["desconto_percentagem"] = line.discount
        return item

    def _prepare_text_line(self, line, artigo_id, tax_line):
        """Issue a free-text line on the dummy article at zero price.

        The API has no text lines, so the text rides a catalog article
        with quantity 1 and price 0; ``descricao`` carries the text.
        Section headers are wrapped in asterisks to read as comments.
        Tax context mirrors the document's first product line — the
        value is zero either way.
        """
        item = {
            "artigo_id": artigo_id,
            "descricao": self._text_line_description(line),
            "quantidade": "1.000",
            "preco_unitario_centimos": 0,
            "taxa_iva": self._line_tax_rate(tax_line),
        }
        motivo = self._line_exemption_code(tax_line)
        if motivo:
            item["motivo_isencao"] = motivo
        return item

    def _text_line_description(self, line):
        """Line text; section headers wrapped in asterisks as comments."""
        text = (line.name or "").strip()
        if line.display_type != "line_note":
            # 10 wrapper chars ("**** " + " ****") + 245 = 255 max.
            text = f"**** {text[:245]} ****"
        return text[:255]

    def _prepare_rectificativo_lines(self, document, original):
        """Build NC/ND lines referencing the original document's lines."""
        document.ensure_one()
        # Only credit notes consume the original line's creditable
        # quantity; debit notes add a charge and are not capped by it.
        is_credit = self._get_document_type(document) == "NC"
        retificaveis = self._get_retificaveis(document, original)
        retificaveis_by_id = {}
        for entry in retificaveis:
            try:
                retificaveis_by_id[int(entry["id"])] = entry
            except (TypeError, ValueError):
                continue
        claimed = self.env["account.move.line"]
        credited = {}
        items = []
        for line in self._prepare_document_lines(document):
            original_line = self._match_original_line(line, original, claimed)
            claimed |= original_line
            linha_id = original_line.l10n_pt_doc_line_id
            entry = retificaveis_by_id.get(linha_id)
            if entry is None:
                raise exceptions.UserError(
                    self.env._(
                        "Invoice line %(line)s points to FaturaCerto line "
                        "%(remote)s which is not retificable on the "
                        "original document; reconcile it in FaturaCerto.",
                        line=line.display_name,
                        remote=linha_id,
                    )
                )
            if is_credit:
                try:
                    creditable = Decimal(str(entry.get("quantidade_por_creditar")))
                except (InvalidOperation, TypeError, ValueError):
                    creditable = Decimal("NaN")
                credited[linha_id] = credited.get(linha_id, Decimal(0)) + Decimal(
                    str(abs(line.quantity))
                )
                if not creditable.is_finite() or credited[linha_id] > creditable:
                    raise exceptions.UserError(
                        self.env._(
                            "Invoice lines credit more than the original "
                            "FaturaCerto quantity on line %(remote)s; reduce "
                            "the quantities before posting.",
                            remote=linha_id,
                        )
                    )
            item = {
                "linha_referenciada_id": linha_id,
                "artigo_id": entry.get("artigo_id"),
                "descricao": self._line_description(line),
                "quantidade": f"{abs(line.quantity):.3f}",
                "preco_unitario_centimos": self._line_price_cents(line),
                "taxa_iva": self._line_tax_rate(line),
            }
            motivo = self._line_exemption_code(line)
            if motivo:
                item["motivo_isencao"] = motivo
            if line.discount:
                item["desconto_percentagem"] = line.discount
            items.append(item)
        return items

    def _match_original_line(self, line, original, claimed):
        """Find the original invoice line a rectificativo line references.

        Invoices can repeat a product or the same free text on several
        lines, so each note line claims a distinct original line;
        remaining duplicates are told apart by description, then by
        document order. Claimed lines stay matchable as a fallback so
        split credits can still reference the same original line.
        """
        candidates = original.invoice_line_ids.filtered(
            lambda aml: aml.display_type == "product" and aml.l10n_pt_doc_line_id
        )
        if line.product_id:
            matches = candidates.filtered(lambda aml: aml.product_id == line.product_id)
        else:
            name = (line.name or "").strip()
            matches = candidates.filtered(
                lambda aml: not aml.product_id and (aml.name or "").strip() == name
            )
        unclaimed = matches - claimed
        if unclaimed:
            matches = unclaimed
        if len(matches) > 1:
            name = (line.name or "").strip()
            named = matches.filtered(lambda aml: (aml.name or "").strip() == name)
            if named:
                matches = named
        if not matches:
            raise exceptions.UserError(
                self.env._(
                    "Invoice line %(line)s does not match any product "
                    "line of the original invoice %(invoice)s; merge "
                    "or adjust the note lines before posting.",
                    line=line.display_name,
                    invoice=original.display_name,
                )
            )
        if len(matches) > 1:
            matches = matches.sorted(key=lambda aml: (aml.sequence, aml.id))[:1]
        return matches

    def _get_retificaveis(self, document, original):
        result = self._request(
            document.company_id,
            self._document_environment(document),
            "GET",
            f"documentos/{original.l10n_pt_doc_id}/linhas-retificaveis",
        )
        data = result.get("data") if isinstance(result, dict) else None
        linhas = data.get("linhas") if isinstance(data, dict) else None
        if not isinstance(linhas, list) or not all(
            isinstance(entry, dict) and entry.get("id") for entry in linhas
        ):
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto returned an unexpected rectifiable-lines "
                    "response for %(invoice)s; reconcile it in FaturaCerto.",
                    invoice=original.display_name,
                )
            )
        return linhas

    def _line_description(self, line):
        """Return the line description sent to FaturaCerto.

        ``line.name`` may be empty (custom lines or products without a
        description); fall back to the product name and refuse to send
        an empty ``descricao``, which the API rejects with a 422.
        """
        description = (line.name or "").strip() or (line.product_id.name or "").strip()
        if not description:
            raise exceptions.UserError(
                self.env._(
                    "Invoice line %(line)s has no description for "
                    "FaturaCerto; set the line description before posting.",
                    line=line.display_name,
                )
            )
        return description[:255]

    def _resolve_artigo(self, line, articles):
        """Return the catalog article id, creating it via get-or-create."""
        product = line.product_id
        if product and product.default_code:
            referencia = product.default_code[:60]
        elif product:
            referencia = f"ODOO-P{product.id}"
        else:
            digest = hashlib.sha1((line.name or "").strip().encode()).hexdigest()[:12]
            referencia = f"ODOO-DESC-{digest}"
        if referencia in articles:
            return articles[referencia]
        tax = line.tax_ids[0] if line.tax_ids else None
        unidade = "UN"
        if product and product.uom_id:
            unidade = (product.uom_id.name or "UN")[:12]
        payload = {
            "referencia": referencia,
            "descricao": self._line_description(line),
            "tipo": (
                "mercadoria" if product and product.type != "service" else "servico"
            ),
            "unidade": unidade,
            "taxa_iva": float(tax.amount) if tax else 0.0,
            "preco_unitario_centimos": self._article_price_cents(line),
        }
        return self._get_or_create_artigo(referencia, payload, line.move_id, articles)

    def _resolve_text_artigo(self, articles, document, tax_line):
        """Get-or-create the dummy catalog article for text lines."""
        if TEXT_ARTICLE_REFERENCE in articles:
            return articles[TEXT_ARTICLE_REFERENCE]
        tax = tax_line.tax_ids[0] if tax_line.tax_ids else None
        payload = {
            "referencia": TEXT_ARTICLE_REFERENCE,
            "descricao": "Linhas de texto",
            "tipo": "servico",
            "unidade": "UN",
            "taxa_iva": float(tax.amount) if tax else 0.0,
            "preco_unitario_centimos": 0,
        }
        return self._get_or_create_artigo(
            TEXT_ARTICLE_REFERENCE, payload, document, articles
        )

    def _get_or_create_artigo(self, referencia, payload, document, articles):
        """POST artigos/obter-ou-criar and cache the returned id."""
        result = self._request(
            document.company_id,
            self._document_environment(document),
            "POST",
            "artigos/obter-ou-criar",
            payload=payload,
            expected_status=(200, 201),
            empresa_in_body=True,
        )
        artigo_id = (
            (result.get("data") or {}).get("id") if isinstance(result, dict) else None
        )
        if not artigo_id:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto did not return an article id for %(doc)s.",
                    doc=document.display_name,
                )
            )
        articles[referencia] = artigo_id
        return artigo_id

    @staticmethod
    def _line_net_price(line):
        """Net unit price in the document currency, VAT-backed-out."""
        price = Decimal(str(line.price_unit))
        tax = line.tax_ids[0] if len(line.tax_ids) == 1 else None
        if tax and tax.price_include and tax.amount:
            price = price / (Decimal(1) + Decimal(str(tax.amount)) / Decimal(100))
        return price

    @classmethod
    def _line_price_cents(cls, line):
        """Net unit price in cents, removing included VAT when needed."""
        price = cls._line_net_price(line)
        return int((price * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    def _article_price_cents(self, line):
        """Catalog price in EUR cents.

        The article catalog carries no currency: prices are stored in
        the fiscal base (EUR) even when the issued document uses
        another currency.
        """
        move = line.move_id
        price = self._line_net_price(line)
        eur = self.env.ref("base.EUR")
        if move.currency_id != eur:
            price = Decimal(
                str(
                    move.currency_id._convert(
                        float(price),
                        eur,
                        move.company_id,
                        move.invoice_date or fields.Date.today(),
                        round=False,
                    )
                )
            )
        return int((price * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    def _line_tax_rate(self, line):
        if len(line.tax_ids) != 1:
            raise exceptions.UserError(
                self.env._(
                    "Invoice line %(line)s must have exactly one tax for FaturaCerto.",
                    line=line.display_name,
                )
            )
        return self._tax_rate_code(line.tax_ids[0], line)

    def _line_exemption_code(self, line):
        if len(line.tax_ids) != 1:
            return None
        tax = line.tax_ids[0]
        if tax.amount != 0:
            return None
        code = tax.l10n_pt_tax_exemption_reason
        if not code:
            raise exceptions.UserError(
                self.env._(
                    "The zero-percent tax on invoice line %(line)s has no "
                    "VAT exemption reason; set it on the tax before issuing.",
                    line=line.display_name,
                )
            )
        if code in UNSUPPORTED_EXEMPTION_CODES:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto does not accept exemption reason %(code)s "
                    "on invoice line %(line)s; pick another reason on the tax.",
                    code=code,
                    line=line.display_name,
                )
            )
        return code

    def _tax_rate_code(self, tax, line):
        if (
            tax.amount_type != "percent"
            or tax.type_tax_use != "sale"
            or tax.country_id.code != "PT"
        ):
            raise exceptions.UserError(
                self.env._(
                    "The tax on invoice line %(line)s is not a mainland "
                    "Portuguese sales tax supported by FaturaCerto.",
                    line=line.display_name,
                )
            )
        for document_type in ("invoice", "refund"):
            rows = tax.repartition_line_ids.filtered_domain(
                [
                    ("document_type", "=", document_type),
                    ("repartition_type", "=", "tax"),
                ]
            )
            if len(rows) != 1 or rows.factor_percent != 100:
                raise exceptions.UserError(
                    self.env._(
                        "The tax on invoice line %(line)s has a "
                        "non-standard repartition that FaturaCerto cannot "
                        "issue.",
                        line=line.display_name,
                    )
                )
        rate = f"{tax.amount:.2f}"
        if rate not in VALID_TAX_RATES:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto only supports the fiscal-space IVA rates "
                    "(0%%, 4%%, 6%%, 9%%, 12%%, 13%%, 16%%, 22%% or 23%%); "
                    "the tax on invoice line %(line)s uses %(rate)s%%.",
                    line=line.display_name,
                    rate=tax.amount,
                )
            )
        return rate

    def _prepare_document_client(self, document):
        """Upsert the partner as a FaturaCerto client; return its id.

        Partners with a usable tax ID upsert by NIF. Partners without
        one — including the Consumidor Final tax ID — get a dedicated
        NIF-less client so the invoice still carries their name and
        address.
        """
        partner = document.partner_id
        # ``commercial_partner_id`` only exists on account sources;
        # other sources (e.g. stock pickings) resolve it through the
        # partner itself.
        commercial = (
            getattr(document, "commercial_partner_id", None)
            or partner.commercial_partner_id
            or partner
        )
        vat = re.sub(r"\s+", "", commercial.vat or "")
        if not vat or vat.upper() in (
            CONSUMER_FISCAL_ID,
            f"PT{CONSUMER_FISCAL_ID}",
        ):
            return self._prepare_anonymous_client(document, partner, commercial)
        country = commercial.country_id or partner.country_id
        if not country:
            raise exceptions.UserError(
                self.env._(
                    "The invoice partner %(partner)s has a tax ID but no "
                    "country; set the country before issuing in FaturaCerto.",
                    partner=commercial.display_name,
                )
            )
        if country.code and vat[:2].upper() == country.code and len(vat) > 2:
            vat = vat[2:]
        if country.code == "PT" and not re.fullmatch(r"[0-9]{9}", vat):
            raise exceptions.UserError(
                self.env._(
                    "The Portuguese tax ID on %(partner)s is not a valid "
                    "9-digit number; fix it before issuing in FaturaCerto.",
                    partner=commercial.display_name,
                )
            )
        payload = self._client_payload(document, partner, commercial)
        payload["nif"] = vat
        environment = self._document_environment(document)
        result = self._request(
            document.company_id,
            environment,
            "POST",
            "clientes",
            payload=payload,
            expected_status=(200, 201),
            empresa_in_body=True,
        )
        cliente_id = self._extract_cliente_id(result)
        if not cliente_id:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto did not return a client id for %(partner)s.",
                    partner=commercial.display_name,
                )
            )
        return cliente_id

    def _client_payload(self, document, partner, commercial):
        """Client fields shared by identified and NIF-less partners.

        ``nif`` is added by the caller when the partner has a usable tax
        ID; the address comes from the invoice partner (delivery
        address), the name and email fall back to the commercial entity.
        """
        country = commercial.country_id or partner.country_id
        payload = {
            "nome": commercial.name,
            "pais": (country.code if country else None) or "PT",
        }
        address = ", ".join(part for part in (partner.street, partner.street2) if part)
        for key, value in (
            ("morada", address),
            ("codigo_postal", partner.zip),
            ("localidade", partner.city),
            ("email", partner.email or commercial.email),
        ):
            if value:
                payload[key] = value
        return payload

    def _prepare_anonymous_client(self, document, partner, commercial):
        """Return the id of the partner's NIF-less FaturaCerto client.

        The API never deduplicates NIF-less clients, so the remote id is
        kept on the partner (per company) and refreshed with PATCH on
        each invoice; a 404 means the remote client is gone and a fresh
        POST creates a new one.
        """
        company = document.company_id
        environment = self._document_environment(document)
        payload = self._client_payload(document, partner, commercial)
        cliente_id = partner.with_company(company).sudo().l10n_pt_faturacerto_cliente_id
        if cliente_id:
            result = self._request(
                company,
                environment,
                "PATCH",
                f"clientes/{cliente_id}",
                payload=payload,
                expected_status=(200, 404),
            )
            remote_id = self._extract_cliente_id(result)
            if remote_id:
                return int(remote_id)
        result = self._request(
            company,
            environment,
            "POST",
            "clientes",
            payload=payload,
            expected_status=(200, 201),
            empresa_in_body=True,
        )
        cliente_id = self._extract_cliente_id(result)
        if not cliente_id:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto did not return a client id for %(partner)s.",
                    partner=commercial.display_name,
                )
            )
        partner.with_company(company).sudo().l10n_pt_faturacerto_cliente_id = int(
            cliente_id
        )
        return int(cliente_id)

    @staticmethod
    def _extract_cliente_id(result):
        data = result.get("data") if isinstance(result, dict) else None
        return data.get("id") if isinstance(data, dict) else None

    # -- Remote document handling -------------------------------------------

    def _check_remote_result(self, document, result):
        mismatch = exceptions.UserError(
            self.env._(
                "FaturaCerto document %(remote)s does not match invoice "
                "%(invoice)s; reconcile it in FaturaCerto before posting "
                "again.",
                remote=(result.get("data") or {}).get("id")
                if isinstance(result, dict)
                else "?",
                invoice=document.display_name,
            )
        )
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, dict):
            raise mismatch
        doc_type = self._get_document_type(document)
        remote_id = data.get("id")
        if (
            data.get("tipo_documento") != doc_type
            or not isinstance(remote_id, int)
            or remote_id <= 0
        ):
            raise mismatch
        number = data.get("numero_completo")
        if not isinstance(number, str) or not number.strip():
            raise mismatch
        if data.get("data_emissao") != fields.Date.to_string(document.invoice_date):
            raise mismatch
        currency = document.currency_id
        expected_totals = (
            ("total_liquido_centimos", abs(document.amount_untaxed)),
            ("total_centimos", abs(document.amount_total)),
        )
        if currency.name == "EUR":
            for key, expected in expected_totals:
                try:
                    value = float(data.get(key)) / 100
                except (TypeError, ValueError):
                    raise mismatch from None
                if currency.compare_amounts(value, expected) != 0:
                    raise mismatch
        else:
            # Remote totals are always reported in EUR (the fiscal
            # base); compare them against the converted local totals.
            # Per-line cent rounding on both sides allows a small
            # tolerance proportional to the line count.
            eur = self.env.ref("base.EUR")
            company = document.company_id
            date = document.invoice_date or fields.Date.today()
            tolerance = 0.01 + 0.005 * len(
                self._document_issue_lines(document, doc_type)
            )
            for key, expected in expected_totals:
                try:
                    value = float(data.get(key)) / 100
                except (TypeError, ValueError):
                    raise mismatch from None
                local = currency._convert(expected, eur, company, date, round=False)
                if abs(value - local) > tolerance:
                    raise mismatch
        return remote_id, number.strip()

    def _store_line_ids(self, document, result):
        """Persist remote line ids on the invoice lines, in payload order."""
        data = result.get("data") if isinstance(result, dict) else None
        remote_lines = data.get("linhas") if isinstance(data, dict) else None
        lines = self._document_issue_lines(document, self._get_document_type(document))
        if (
            not isinstance(remote_lines, list)
            or len(remote_lines) != len(lines)
            or not all(isinstance(entry, dict) for entry in remote_lines)
        ):
            _logger.warning(
                "FaturaCerto returned %s lines for %s; remote line ids "
                "were not stored.",
                len(remote_lines) if isinstance(remote_lines, list) else "?",
                document.display_name,
            )
            return
        for line, entry in zip(lines, remote_lines, strict=True):
            if entry.get("id"):
                line.l10n_pt_doc_line_id = int(entry["id"])
