# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo.tools import SQL
from odoo.tools.sql import column_exists, create_column

from .models.account_tax_group import L10N_PT_TAX_GROUP_DATA


def seed_tax_group_data(env):
    """
    Set the region and SAF-T category on PT tax groups of companies whose
    chart was loaded before this module was installed. Charts loaded
    afterwards get the values from the chart template itself; fields
    already set (by the template or by the user) are never overwritten.
    """
    TaxGroup = env["account.tax.group"]
    for company in env["res.company"].search([]):
        if company.account_fiscal_country_id.code != "PT":
            continue
        prefixes = {company.id, company.root_id.id}
        for xmlid, (region, category) in L10N_PT_TAX_GROUP_DATA.items():
            group = TaxGroup.browse()
            for prefix in prefixes:
                group = env.ref(f"account.{prefix}_{xmlid}", raise_if_not_found=False)
                if group:
                    break
            if not group:
                continue
            vals = {
                field: value
                for field, value in (
                    ("l10n_pt_tax_region", region),
                    ("l10n_pt_tax_category", category),
                )
                if not group[field]
            }
            if vals:
                group.write(vals)


def preserve_legacy_vat(cr):
    """
    Snapshot each move's legacy exemption reason code into
    l10n_pt_legacy_vat_exemption_code (never overwrites).
    """
    if column_exists(cr, "account_move", "l10npt_vat_exempt_reason") and column_exists(
        cr, "account_l10n_pt_vat_exempt_reason", "code"
    ):
        if not column_exists(cr, "account_move", "l10n_pt_legacy_vat_exemption_code"):
            create_column(
                cr, "account_move", "l10n_pt_legacy_vat_exemption_code", "varchar"
            )
        cr.execute(
            """
            UPDATE account_move AS move
               SET l10n_pt_legacy_vat_exemption_code = reason.code
              FROM account_l10n_pt_vat_exempt_reason AS reason
             WHERE move.l10npt_vat_exempt_reason = reason.id
               AND move.l10n_pt_legacy_vat_exemption_code IS NULL
            """
        )


def apply_legacy_tax_regions(env):
    """
    Map legacy account.tax fiscal zone values onto the tax group PT
    region, only where every tax of the group agrees on a single
    non-default zone. Inferred Mainland defaults and conflicting zones
    are preserved.
    """
    if not column_exists(env.cr, "account_tax", "l10n_pt_fiscal_zone"):
        return
    column = "l10n_pt_fiscal_zone"
    rows = env.execute_query(
        SQL(
            """
            SELECT tax_group_id, array_agg(DISTINCT %s)
              FROM account_tax
             WHERE tax_group_id IS NOT NULL AND %s IS NOT NULL
             GROUP BY tax_group_id
            """,
            SQL.identifier(column),
            SQL.identifier(column),
        )
    )
    regions = {
        group_id: zones[0]
        for group_id, zones in rows
        if len(zones) == 1 and zones[0] in ("PT-MA", "PT-AC")
    }
    for group in (
        env["account.tax.group"]
        .browse(regions)
        .filtered(lambda group: group.country_code == "PT")
    ):
        group.l10n_pt_tax_region = regions[group.id]


def pre_init_hook(env):
    preserve_legacy_vat(env.cr)


def post_init_hook(env):
    seed_tax_group_data(env)
    apply_legacy_tax_regions(env)
