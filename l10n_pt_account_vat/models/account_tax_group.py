# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# Copyright (C) 2026 Odoo S.A.
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models

from .account_tax import (
    L10N_PT_TAX_CATEGORIES_SELECTION,
    L10N_PT_TAX_REGIONS_SELECTION,
)

# Region and SAF-T tax category of each standard PT tax group, keyed by
# chart template record id. Both fields stay user-editable; these values
# only seed groups that do not have them yet.
L10N_PT_TAX_GROUP_DATA = {
    "tax_group_iva_0": ("PT-ALL", "E"),
    "tax_group_iva_4": ("PT-AC", "R"),
    "tax_group_iva_5": ("PT-MA", "R"),
    "tax_group_iva_6": ("PT", "R"),
    "tax_group_iva_9": ("PT-AC", "I"),
    "tax_group_iva_12": ("PT-MA", "I"),
    "tax_group_iva_13": ("PT", "I"),
    "tax_group_iva_16": ("PT-AC", "N"),
    "tax_group_iva_22": ("PT-MA", "N"),
    "tax_group_iva_23": ("PT", "N"),
}


class AccountTaxGroup(models.Model):
    _inherit = "account.tax.group"

    l10n_pt_tax_region = fields.Selection(
        selection=L10N_PT_TAX_REGIONS_SELECTION,
        string="Region (PT)",
    )
    l10n_pt_tax_category = fields.Selection(
        selection=L10N_PT_TAX_CATEGORIES_SELECTION,
        string="Tax Category (PT)",
    )
