# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
# Reference: https://faturacerto.pt/documentacao/api (OpenAPI 3.1)


import hashlib
import json
import logging
from datetime import timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from odoo import exceptions, fields, models

from odoo.addons.l10n_pt_account_faturacerto.models import (
    l10n_pt_fiscal_provider_faturacerto_document as fc_document,
)

_logger = logging.getLogger(__name__)

# AT transport document types FaturaCerto issues through POST /guias;
# GC (consignment) is retired provider-side.
TRANSPORT_DOC_TYPES = ("GT", "GR", "GA")
# Guias are unvalued transport documents — like the InvoiceXpress
# prior art, lines go out at zero price and the catalog article
# supplies the value if the guide is later invoiced.
LISBON_TZ = ZoneInfo("Europe/Lisbon")


# pylint: disable=consider-merging-classes-inherited
class L10nPtFiscalProviderFaturacerto(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    # -- Document type ------------------------------------------------------

    def _transport_document_type(self, picking):
        """AT transport code for a picking, or False when unsupported.

        A typed series pick decides the type (same rule as invoices);
        otherwise the operation type's ``l10n_pt_doc_type`` applies.
        Only GT/GR/GA are transport documents — anything else resolves
        to False so issuance fails with a clear error.
        """
        picking.ensure_one()
        series = picking.l10n_pt_doc_series_id
        if (
            series
            and series.provider_id in self
            and series.doc_type in TRANSPORT_DOC_TYPES
        ):
            return series.doc_type
        doc_type = picking.picking_type_id.l10n_pt_doc_type or picking.l10n_pt_doc_type
        return doc_type if doc_type in TRANSPORT_DOC_TYPES else False

    # -- Validation ---------------------------------------------------------

    def _check_transport_document(self, picking):
        """Reject unsupported pickings and missing configuration.

        Runs before validation (through ``button_validate``) and again
        inside ``_create_transport_document``; at pre-validation time
        only ``move_ids`` exist, so the per-line checks inspect moves.
        """
        picking.ensure_one()
        doc_type = self._transport_document_type(picking)
        if doc_type not in TRANSPORT_DOC_TYPES:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto issues only transport documents "
                    "(GT/GR/GA) on deliveries; %(type)s is not "
                    "supported.",
                    type=doc_type or self.env._("none"),
                )
            )
        if picking.company_id.currency_id.name != "EUR":
            raise exceptions.UserError(
                self.env._("FaturaCerto transport documents require EUR.")
            )
        if not self._is_available(picking.picking_type_id):
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto is not configured for operation type "
                    "%(type)s: set the API key and environment on "
                    "the company.",
                    type=picking.picking_type_id.display_name,
                )
            )
        environment = self._document_environment(picking)
        if environment == "production" and self.env[
            "ir.config_parameter"
        ].sudo().get_bool("database.is_neutralized"):
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto production mode is not allowed on a "
                    "neutralized database; use the sandbox or a real database."
                )
            )
        moves = picking.move_ids.filtered(
            lambda move: move.product_id and move.state != "cancel"
        )
        if not moves:
            raise exceptions.UserError(
                self.env._(
                    "Delivery %(picking)s has no products to transport.",
                    picking=picking.display_name,
                )
            )
        for move in moves:
            if move.product_id.type == "service":
                raise exceptions.UserError(
                    self.env._(
                        "Transport documents can only carry goods; "
                        "move %(move)s ships the service product "
                        "%(product)s.",
                        move=move.display_name,
                        product=move.product_id.display_name,
                    )
                )
            tax = self._transport_move_tax(move)
            self._tax_rate_code(tax, move)
            if tax.amount == 0:
                self._transport_exemption_code(tax, move)

    def _transport_move_tax(self, move):
        """Resolve the single sales tax reported on a transport line.

        Same fallback chain as the InvoiceXpress prior art: sale order
        line tax, product sale tax, then the company default sale tax.
        """
        move.ensure_one()
        # ``sale_line_id`` only exists with ``sale_stock`` installed.
        sale_line = move.sale_line_id if "sale_line_id" in move._fields else False
        taxes = sale_line.tax_ids if sale_line else move.product_id.taxes_id
        taxes = taxes.filtered(
            lambda tax: tax.type_tax_use == "sale" and tax.company_id == move.company_id
        )
        if not taxes and move.company_id.account_sale_tax_id:
            taxes = move.company_id.account_sale_tax_id
        if len(taxes) != 1:
            raise exceptions.UserError(
                self.env._(
                    "Move %(move)s must resolve to exactly one sales "
                    "tax for FaturaCerto; found %(count)s. Set the "
                    "tax on the sale order line, the product or the "
                    "company default.",
                    move=move.display_name,
                    count=len(taxes),
                )
            )
        return taxes[0]

    def _transport_exemption_code(self, tax, line):
        """VAT exemption reason for a zero-rated transport line."""
        code = tax.l10n_pt_tax_exemption_reason
        if not code:
            raise exceptions.UserError(
                self.env._(
                    "The zero-percent tax on %(line)s has no VAT "
                    "exemption reason; set it on the tax before issuing.",
                    line=line.display_name,
                )
            )
        if code in fc_document.UNSUPPORTED_EXEMPTION_CODES:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto does not accept exemption reason "
                    "%(code)s on %(line)s; pick another reason on the tax.",
                    code=code,
                    line=line.display_name,
                )
            )
        return code

    # -- Payload ------------------------------------------------------------

    def _prepare_transport_document(self, picking):
        """Build the POST /guias body (without referencia_externa)."""
        picking.ensure_one()
        doc_type = self._transport_document_type(picking)
        moment = picking.date_done or picking.scheduled_date
        if not moment:
            moment = fields.Datetime.now()
        on_date = moment.date()
        vals = {
            "serie_id": self._resolve_series(picking, doc_type, on_date=on_date),
            "movimento_inicio": self._transport_movimento_inicio(moment),
            "data_emissao": fields.Date.to_string(on_date),
        }
        # GA moves the company's own assets: no customer, the
        # recipient is the company itself.
        if doc_type != "GA" and picking.partner_id:
            cliente_id = self._prepare_document_client(picking)
            if cliente_id:
                vals["cliente_id"] = cliente_id
        vals["origem"] = self._transport_address(picking.company_id.partner_id)
        destino = picking.partner_id or picking.company_id.partner_id
        vals["destino"] = self._transport_address(destino)
        if picking.l10n_pt_doc_license_plate:
            vals["matricula"] = picking.l10n_pt_doc_license_plate[:20]
        vals["linhas"] = self._prepare_transport_lines(picking)
        return vals

    @staticmethod
    def _transport_movimento_inicio(moment):
        """Transport start as ISO date-time in the AT timezone.

        ``date_done``/``scheduled_date`` are stored in UTC; the AT
        expects the local time the goods start moving.
        """
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(LISBON_TZ).isoformat(timespec="seconds")

    @staticmethod
    def _transport_address(partner):
        """Build an ``Endereco`` payload from a partner."""
        address = {"pais": partner.country_id.code or "PT"}
        morada = ", ".join(part for part in (partner.street, partner.street2) if part)
        if morada:
            address["morada"] = morada
        if partner.zip:
            address["codigo_postal"] = partner.zip
        if partner.city:
            address["localidade"] = partner.city
        return address

    def _prepare_transport_lines(self, picking):
        """Build ``linhas`` from the picking's done move lines."""
        picking.ensure_one()
        move_lines = picking.move_line_ids.filtered(
            lambda line: line.quantity_product_uom > 0
        )
        if not move_lines:
            raise exceptions.UserError(
                self.env._(
                    "Delivery %(picking)s has no done quantities to transport.",
                    picking=picking.display_name,
                )
            )
        articles = {}
        items = []
        for line in move_lines:
            move = line.move_id
            tax = self._transport_move_tax(move)
            item = {
                "artigo_id": self._resolve_transport_artigo(
                    line, tax, articles, picking
                ),
                "descricao": self._transport_line_description(line)[:255],
                "quantidade": f"{line.quantity_product_uom:.3f}",
                "unidade": (line.product_id.uom_id.name or "UN")[:12],
                "preco_unitario_centimos": 0,
                "taxa_iva": self._tax_rate_code(tax, line),
            }
            if tax.amount == 0:
                item["motivo_isencao"] = self._transport_exemption_code(tax, line)
            items.append(item)
        return items

    @staticmethod
    def _transport_line_description(line):
        """Line text: the move's picking description, else the product."""
        return (
            (line.move_id.description_picking or "").strip()
            or line.product_id.display_name
            or ""
        )

    def _resolve_transport_artigo(self, line, tax, articles, picking):
        """Get-or-create the catalog article for a transport line.

        Guias only carry goods, so the article is always ``mercadoria``;
        service products are rejected earlier in the pre-issue checks.
        """
        product = line.product_id
        referencia = (product.default_code or f"ODOO-P{product.id}")[:60]
        if referencia in articles:
            return articles[referencia]
        payload = {
            "referencia": referencia,
            "descricao": (product.name or product.display_name)[:255],
            "tipo": "mercadoria",
            "unidade": (product.uom_id.name or "UN")[:12],
            "taxa_iva": float(tax.amount),
            "preco_unitario_centimos": 0,
        }
        return self._get_or_create_artigo(referencia, payload, picking, articles)

    # -- Issuance -----------------------------------------------------------

    def _create_transport_document(self, picking):
        """Issue a guia through ``POST /guias``.

        A picking can produce several guias: every call issues a new
        remote document. ``referencia_externa`` carries the registry
        row count so identical payloads still get distinct references —
        an ambiguous retry replays the same reference while a deliberate
        reissue gets a fresh one.
        """
        picking.ensure_one()
        picking.check_access("write")
        if picking.l10n_pt_doc_provider_id.code != "faturacerto":
            raise exceptions.UserError(
                self.env._(
                    "The document %(doc)s is not assigned to the FaturaCerto provider.",
                    doc=picking.display_name,
                )
            )
        if picking.state != "done":
            raise exceptions.UserError(
                self.env._(
                    "Validate the delivery before issuing the "
                    "FaturaCerto transport document."
                )
            )
        self._check_transport_document(picking)
        payload = self._prepare_transport_document(picking)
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
        tx_id = hashlib.sha256(f"{seed}:{picking.id}".encode()).hexdigest()[:16]
        sequence = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search_count([("related_ref", "=", f"stock.picking,{picking.id}")])
            + 1
        )
        payload["referencia_externa"] = f"ODOO-{tx_id}-{sequence}-{fingerprint}"
        company = picking.company_id
        environment = self._document_environment(picking)
        result = self._request(
            company,
            environment,
            "POST",
            "guias",
            payload=payload,
            expected_status=(201, 200),
            empresa_in_body=True,
            confirm_retry=True,
        )
        remote_id, number = self._check_remote_guia(picking, result, payload)
        # ``additional`` moves the picking's document pointer to the
        # newest guia; the registry keeps every issued document.
        picking._l10n_pt_store_document(remote_id, number, additional=True)
        self._register_transport_document(picking, result, environment, payload)

    def _check_remote_guia(self, picking, result, payload):
        """Verify the POST /guias response before storing the link."""
        picking.ensure_one()
        mismatch = exceptions.UserError(
            self.env._(
                "FaturaCerto transport document %(remote)s does not "
                "match delivery %(picking)s; reconcile it in "
                "FaturaCerto before issuing again.",
                remote=(result.get("data") or {}).get("id")
                if isinstance(result, dict)
                else "?",
                picking=picking.display_name,
            )
        )
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, dict):
            raise mismatch
        doc_type = self._transport_document_type(picking)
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
        if data.get("data_emissao") != payload["data_emissao"]:
            raise mismatch
        # Unvalued guias may be priced from the catalog remotely, so
        # totals are only verified when the payload carries prices.
        if any(line["preco_unitario_centimos"] for line in payload["linhas"]):
            net = iva = 0
            for line in payload["linhas"]:
                line_net = int(
                    (
                        Decimal(str(line["quantidade"]))
                        * Decimal(line["preco_unitario_centimos"])
                    ).quantize(Decimal(1), rounding=ROUND_HALF_UP)
                )
                net += line_net
                iva += int(
                    (Decimal(line_net) * Decimal(line["taxa_iva"]) / 100).quantize(
                        Decimal(1), rounding=ROUND_HALF_UP
                    )
                )
            for key, expected in (
                ("total_liquido_centimos", net),
                ("total_centimos", net + iva),
            ):
                try:
                    value = int(data.get(key))
                except (TypeError, ValueError):
                    raise mismatch from None
                if value != expected:
                    raise mismatch
        return remote_id, number.strip()

    def _register_transport_document(self, picking, result, environment, payload):
        """Store the issued guia in the fiscal registry.

        Every provider-issued transport document gets a
        ``document_kind = "transport"`` row; several rows may share the
        same ``related_ref`` picking.
        """
        picking.ensure_one()
        data = result.get("data") if isinstance(result, dict) else {}
        remote_id = data.get("id")
        if not remote_id:
            return
        number = data.get("numero_completo") or ""
        links = data.get("links")
        links = links if isinstance(links, dict) else {}
        vals = {
            "provider": self.code,
            "company_id": picking.company_id.id,
            "doc_type": data.get("tipo_documento")
            or self._transport_document_type(picking),
            "document_kind": "transport",
            "remote_id": str(remote_id),
            "name": number or False,
            "atcud": data.get("atcud") or False,
            "date": fields.Date.to_date(data.get("data_emissao"))
            or fields.Date.context_today(picking),
            "currency_id": picking.company_id.currency_id.id,
            "amount_total": self._cents_to_amount(data.get("total_centimos")),
            "environment": environment,
            "referencia_externa": payload.get("referencia_externa"),
            "preview_url": links.get("pdf") or False,
        }
        try:
            self.env["l10n_pt.fiscal.document"].sudo()._register_document(
                vals, source=picking
            )
        except Exception:
            # The remote guia is already issued; a registry failure must
            # not roll the validation back and wedge every retry. The
            # picking still carries the provider identity through
            # l10n_pt_doc_id; only the audit row is lost.
            _logger.exception(
                "FaturaCerto transport document %s could not be "
                "registered in the fiscal registry",
                remote_id,
            )

    # -- Cancellation -------------------------------------------------------

    def _cancel_transport_documents(self, picking):
        """Void every issued guia of the picking through ``/guias/{id}/anular``.

        A picking can carry several transport documents; cancelling it
        annuls all of them, remote-first like the account flow. Each
        registry row mirrors its own remote state, so a retry skips
        documents already annulled.
        """
        picking.ensure_one()
        documents = picking._l10n_pt_fiscal_documents()
        if not documents:
            return
        motivo = (
            self.env.context.get("l10n_pt_doc_cancel_reason") or "Anulado no Odoo"
        ).strip()
        if len(motivo) > 50:
            raise exceptions.UserError(
                self.env._(
                    "The cancellation reason is longer than 50 "
                    "characters; shorten it before cancelling %(doc)s.",
                    doc=picking.display_name,
                )
            )
        for document in documents.sorted("id"):
            remote_id = document.remote_id
            if not str(remote_id).isdigit() or int(remote_id) <= 0:
                raise exceptions.UserError(
                    self.env._(
                        "The FaturaCerto document identifier on %(doc)s is invalid.",
                        doc=picking.display_name,
                    )
                )
            environment = (
                document.environment
                or picking.company_id.l10n_pt_faturacerto_environment
            )
            detail = self._request(
                picking.company_id,
                environment,
                "GET",
                f"guias/{remote_id}",
            )
            data = detail.get("data") if isinstance(detail, dict) else None
            if not (isinstance(data, dict) and data.get("estado") == "anulado"):
                # The API refuses to annul guias already invoiced (422);
                # that error propagates and blocks the local cancel.
                self._request(
                    picking.company_id,
                    environment,
                    "POST",
                    f"guias/{remote_id}/anular",
                    payload={"motivo": motivo},
                    expected_status=200,
                )
            document.action_cancel()
