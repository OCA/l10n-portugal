# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)

# Stored document types move from the InvoiceXpress/transport
# vocabulary to AT document type codes.
DOC_TYPE_MAP = {
    "transport": "GT",
    "shipping": "GR",
    "devolution": "GD",
}


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Provider = env["l10n_pt.fiscal.provider"]
    provider = Provider.browse()
    if "invoicexpress" in Provider._provider_codes():
        provider = Provider._register_provider("invoicexpress")
    else:
        _logger.info(
            "InvoiceXpress provider code is not installed; skipping "
            "fiscal provider backfill."
        )
    provider_id = provider.id or False

    # Operation types configured for InvoiceXpress get the provider
    # and the AT document type, without replacing an existing setup.
    if provider_id and column_exists(
        cr, "stock_picking_type", "invoicexpress_doc_type"
    ):
        for old, new in DOC_TYPE_MAP.items():
            cr.execute(
                """
                UPDATE stock_picking_type
                   SET l10n_pt_doc_type = %s,
                       l10n_pt_doc_provider_id = %s
                 WHERE invoicexpress_doc_type = %s
                   AND l10n_pt_doc_provider_id IS NULL
                """,
                (new, provider_id, old),
            )

    # Issued transport documents keep their remote identity on the
    # framework fields. Databases migrated through the linear 20.0
    # scripts already carry l10n_pt_doc_id/l10n_pt_doc_number; bases
    # coming straight from 19.0 still use the invoicexpress_* columns.
    if column_exists(cr, "stock_picking", "invoicexpress_id"):
        cr.execute(
            """
            UPDATE stock_picking
               SET l10n_pt_doc_id = invoicexpress_id,
                   l10n_pt_doc_number = invoicexpress_number
             WHERE invoicexpress_id IS NOT NULL
               AND l10n_pt_doc_id IS NULL
            """
        )
    if column_exists(cr, "stock_picking", "l10n_pt_doc_type"):
        for old, new in DOC_TYPE_MAP.items():
            # Linear-migrated values stored on l10n_pt_doc_type
            cr.execute(
                "UPDATE stock_picking SET l10n_pt_doc_type = %s "
                "WHERE l10n_pt_doc_type = %s",
                (new, old),
            )
            # 19.0 values still on invoicexpress_doc_type
            if column_exists(cr, "stock_picking", "invoicexpress_doc_type"):
                cr.execute(
                    "UPDATE stock_picking SET l10n_pt_doc_type = %s "
                    "WHERE invoicexpress_doc_type = %s "
                    "AND l10n_pt_doc_type IS NULL",
                    (new, old),
                )
    if provider_id:
        cr.execute(
            """
            UPDATE stock_picking
               SET l10n_pt_doc_provider_id = %s
             WHERE l10n_pt_doc_id IS NOT NULL
               AND l10n_pt_doc_id <> ''
               AND l10n_pt_doc_provider_id IS NULL
            """,
            (provider_id,),
        )
    if column_exists(cr, "stock_picking", "license_plate") and column_exists(
        cr, "stock_picking", "l10n_pt_doc_license_plate"
    ):
        cr.execute(
            """
            UPDATE stock_picking
               SET l10n_pt_doc_license_plate = license_plate
             WHERE license_plate IS NOT NULL
               AND l10n_pt_doc_license_plate IS NULL
            """
        )
