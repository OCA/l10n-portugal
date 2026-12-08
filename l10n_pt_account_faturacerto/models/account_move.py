# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models


class AccountMove(models.Model):
    _inherit = "account.move"

    l10n_pt_faturacerto_cliente_id = fields.Integer(
        string="FaturaCerto Client ID",
        related="partner_id.l10n_pt_faturacerto_cliente_id",
        readonly=True,
    )
