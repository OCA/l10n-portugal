# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    l10n_pt_faturacerto_cliente_id = fields.Integer(
        string="FaturaCerto Client ID",
        company_dependent=True,
        copy=False,
        readonly=True,
        help="Remote FaturaCerto client id for partners without a usable "
        "tax ID. NIF-less clients are never deduplicated by the API, so "
        "the id is stored here (per company) and refreshed on each "
        "invoice.",
    )
