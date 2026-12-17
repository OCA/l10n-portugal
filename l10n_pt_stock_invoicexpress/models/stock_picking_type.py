# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class StockPickingType(models.Model):
    _inherit = "stock.picking.type"

    invoicexpress_include_uom = fields.Boolean(
        string="Include UoM in Descriptions",
        default=False,
        help="If checked, the Unit of Measure will be included "
        "in the line descriptions sent to InvoiceXpress.",
    )
    invoicexpress_provider_code = fields.Selection(
        related="l10n_pt_doc_provider_id.code"
    )
