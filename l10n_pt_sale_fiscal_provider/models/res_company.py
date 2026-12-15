# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, exceptions, fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_pt_sale_provider_id = fields.Many2one(
        "l10n_pt.fiscal.provider",
        string="Sales Fiscal Provider",
        ondelete="restrict",
        copy=False,
        help="Provider for issuing new fiscal sales documents for this company.",
    )

    @api.constrains(
        "l10n_pt_sale_provider_id",
        "account_fiscal_country_id",
        "country_id",
        "parent_id",
    )
    def _check_l10n_pt_sale_provider_country(self):
        for company in self:
            if (
                company.l10n_pt_sale_provider_id
                and company.account_fiscal_country_id.code != "PT"
            ):
                raise exceptions.ValidationError(
                    self.env._(
                        "A sales fiscal provider can only be configured for a "
                        "company with Portugal as its fiscal country."
                    )
                )
