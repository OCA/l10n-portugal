# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, exceptions, fields, models
from odoo.tools.misc import format_datetime

from .l10n_pt_fiscal_provider_invoicexpress import TRANSPORT_DOC_TYPES


class StockPicking(models.Model):
    _inherit = "stock.picking"

    invoicexpress_transport_date = fields.Datetime(
        string="InvX Transport Document Date",
        help="Date for the InvoiceXpress transport document. "
        "If not set, the shipping date will be used.",
        copy=False,
    )
    l10npt_transport_doc_due_date = fields.Date(
        "Transport Doc. Validity",
        compute="_compute_l10npt_transport_doc_due_date",
        store=True,
        readonly=False,
    )
    invoicexpress_provider_code = fields.Selection(
        related="l10n_pt_doc_effective_provider_id.code"
    )

    # Transport documents are domestic PT documents: a picking for a
    # partner in another country never gets one, like the 19.0
    # ``can_invoicexpress`` gate. A missing country stays enabled so
    # issuance can raise the "set the partner country" error instead of
    # silently skipping the document.
    @api.depends(
        "l10n_pt_doc_provider_id",
        "l10n_pt_doc_id",
        "picking_type_id",
        "picking_type_id.l10n_pt_doc_provider_id",
        "state",
        "partner_id.country_id",
    )
    def _compute_l10n_pt_doc_enabled(self):
        res = super()._compute_l10n_pt_doc_enabled()
        for picking in self:
            country = picking.partner_id.country_id
            if country and country.code != "PT":
                picking.l10n_pt_doc_enabled = False
        return res

    @api.depends("scheduled_date")
    def _compute_l10npt_transport_doc_due_date(self):
        for doc in self:
            doc.l10npt_transport_doc_due_date = fields.Date.add(
                doc.scheduled_date, days=7
            )

    def _prepare_invoicexpress_lines(self):
        lines = self.move_ids.filtered("quantity")
        # Ensure Taxes are created on InvoiceXpress
        lines.l10npt_invoicexpress_tax_id.action_invoicexpress_tax_create(
            journal=self.picking_type_id
        )
        return [line._prepare_invoicexpress_line_vals() for line in lines]

    def _prepare_invoicexpress_vals(self):
        self.ensure_one()
        exempt_code = self._validate_invoicexpress_tax_exemption()
        doctype = self._invoicexpress_doctype()
        shipping_date = self.invoicexpress_transport_date or fields.Datetime.add(
            fields.Datetime.now(), minutes=5
        )
        customer = self.partner_id.commercial_partner_id
        customer_vals = customer.set_invoicexpress_contact(journal=self.picking_type_id)
        if self.location_id.usage == "internal":  # Outgoing
            address_from = self.picking_type_id.warehouse_id.partner_id
            address_to = self.partner_id
        elif self.location_dest_id.usage == "internal":  # Incoming => Return
            address_from = self.partner_id
            address_to = self.picking_type_id.warehouse_id.partner_id
        else:
            address_from = self.picking_type_id.warehouse_id.partner_id
            address_to = self.partner_id
        addr_from_vals = address_from._prepare_invoicexpress_shipping_vals()
        addr_to_vals = address_to._prepare_invoicexpress_shipping_vals()

        item_vals = self._prepare_invoicexpress_lines()
        vals = {
            doctype: {
                "date": shipping_date.strftime("%d/%m/%Y"),
                "due_date": (
                    self.l10npt_transport_doc_due_date or shipping_date
                ).strftime("%d/%m/%Y"),
                "loaded_at": format_datetime(
                    self.env, shipping_date, dt_format="dd/MM/yyyy HH:mm:ss"
                ),
                "license_plate": self.l10n_pt_doc_license_plate or "",
                "address_from": addr_from_vals,
                "address_to": addr_to_vals,
                "reference": self.origin or "",
                "client": customer_vals,
                "items": item_vals,
            }
        }
        if exempt_code:
            vals[doctype]["tax_exemption"] = exempt_code
        return vals

    def _validate_invoicexpress_tax_exemption(self):
        self.ensure_one()
        taxes = self.move_ids.filtered("quantity").l10npt_invoicexpress_tax_id
        exempt_taxes = taxes.filtered(
            lambda tax: tax.amount_type != "group" and tax.amount == 0
        )
        if missing := exempt_taxes.filtered(
            lambda tax: not tax.l10n_pt_tax_exemption_reason
        ):
            raise exceptions.UserError(
                self.env._(
                    "Set a VAT exemption reason on the zero-rate taxes %(taxes)s "
                    "before sending this transport document to InvoiceXpress.",
                    taxes=", ".join(missing.mapped("display_name")),
                )
            )
        codes = sorted(set(exempt_taxes.mapped("l10n_pt_tax_exemption_reason")))
        if len(codes) > 1:
            raise exceptions.UserError(
                self.env._(
                    "InvoiceXpress accepts one VAT exemption reason per document. "
                    "Split this transport document: its lines use %(codes)s.",
                    codes=", ".join(codes),
                )
            )
        return codes[0] if codes else False

    def _invoicexpress_doctype(self):
        """InvoiceXpress endpoint vocabulary for this picking's AT type."""
        self.ensure_one()
        doc_type = self.picking_type_id.l10n_pt_doc_type or self.l10n_pt_doc_type
        doctype = TRANSPORT_DOC_TYPES.get(doc_type)
        if not doctype:
            raise exceptions.UserError(
                self.env._(
                    "InvoiceXpress cannot issue %(type)s documents on %(picking)s.",
                    type=doc_type or self.env._("none"),
                    picking=self.display_name,
                )
            )
        return doctype
