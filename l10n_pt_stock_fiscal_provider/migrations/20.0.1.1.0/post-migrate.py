# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).


def migrate(cr, version):
    # ``invoicexpress_transport_date`` moved to the provider layer as
    # ``l10n_pt_doc_date``; carry over any value captured before the
    # InvoiceXpress field was removed. This module always updates
    # before l10n_pt_stock_invoicexpress (dependency order), so the
    # legacy column still exists here; the information_schema guard
    # covers databases where it was already dropped.
    cr.execute(
        """
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'stock_picking'
          AND column_name = 'invoicexpress_transport_date'
        """
    )
    if not cr.fetchone():
        return
    cr.execute(
        """
        UPDATE stock_picking
        SET l10n_pt_doc_date = invoicexpress_transport_date
        WHERE invoicexpress_transport_date IS NOT NULL
        """
    )
