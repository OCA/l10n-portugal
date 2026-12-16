# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import models

from odoo.addons.account.models.chart_template import template

from .account_tax_group import L10N_PT_TAX_GROUP_DATA


class AccountChartTemplate(models.AbstractModel):
    _inherit = "account.chart.template"

    @template("pt", "account.tax.group")
    def _get_pt_account_tax_group(self):
        return {
            xmlid: {
                "l10n_pt_tax_region": region,
                "l10n_pt_tax_category": category,
            }
            for xmlid, (region, category) in L10N_PT_TAX_GROUP_DATA.items()
        }
