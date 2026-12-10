# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tools.sql import column_exists, rename_column


def migrate(cr, version):
    # Preserve legacy document overrides before Odoo removes their fields.
    for table in ("sale_order", "stock_picking"):
        if column_exists(cr, table, "l10npt_vat_exempt_reason"):
            rename_column(
                cr,
                table,
                "l10npt_vat_exempt_reason",
                "legacy_l10npt_vat_exempt_reason_id",
            )
