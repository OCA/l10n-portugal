# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import SUPERUSER_ID, api
from odoo.tools.sql import column_exists

# Stored l10n_pt_doc_type values move from the InvoiceXpress vocabulary
# to AT document type codes. VAT MOSS has no AT equivalent; those legacy
# documents collapse into the standard invoice families.
DOC_TYPE_MAP = {
    "invoice": "FT",
    "invoice_receipt": "FR",
    "simplified_invoice": "FS",
    "credit_note": "NC",
    "debit_note": "ND",
    "vat_moss_invoice": "FT",
    "vat_moss_credit_note": "NC",
}


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    provider = env["l10n_pt.fiscal.provider"]._register_provider("invoicexpress")
    provider_id = provider.id
    # Journals already using InvoiceXpress get the provider selected,
    # without replacing a provider already selected on the journal.
    # Doc type alone is not enough: a journal whose type was later set
    # to "none"/cleared still owns issued documents and must keep the
    # provider so those documents stay linked to it.
    cr.execute(
        """
        UPDATE account_journal AS journal
           SET l10n_pt_doc_provider_id = %s
         WHERE journal.l10n_pt_doc_provider_id IS NULL
           AND journal.type = 'sale'
           AND ((journal.invoicexpress_doc_type IS NOT NULL
                 AND journal.invoicexpress_doc_type <> 'none')
                OR EXISTS (
                    SELECT 1 FROM account_move AS move
                     WHERE move.journal_id = journal.id
                       AND move.move_type IN ('out_invoice', 'out_refund')
                       AND move.l10n_pt_doc_id IS NOT NULL
                ))
    """,
        (provider_id,),
    )
    # Credentials stay on res.company — the 19.0 columns
    # (invoicexpress_account_name, invoicexpress_api_key) keep their
    # values and are edited in Settings → Portugal Certified Invoicing.
    cr.execute(
        """
        UPDATE account_move AS move
           SET l10n_pt_doc_provider_id = %s
          FROM account_journal AS journal
         WHERE move.journal_id = journal.id
           AND move.move_type IN ('out_invoice', 'out_refund')
           AND move.l10n_pt_doc_provider_id IS NULL
           AND (move.l10n_pt_doc_id IS NOT NULL
                OR (move.state = 'draft'
                    AND journal.l10n_pt_doc_provider_id = %s))
    """,
        (provider_id, provider_id),
    )
    # Issued documents keep the type they were sent with; the 19.0 schema
    # stored it on account_move.invoicexpress_doc_type.
    if column_exists(cr, "account_move", "invoicexpress_doc_type"):
        for old, new in DOC_TYPE_MAP.items():
            cr.execute(
                """
                UPDATE account_move
                   SET l10n_pt_doc_type = %s
                 WHERE l10n_pt_doc_provider_id = %s
                   AND invoicexpress_doc_type = %s
                """,
                (new, provider_id, old),
            )
        # Keep the provider-side vocabulary on issued documents: VAT MOSS
        # types collapse into FT/NC above, but remote calls (settle,
        # annulment) must keep hitting the vat_moss_* endpoints. Only
        # issued documents qualify — the legacy column was a stored
        # compute, so drafts may hold a stale guess.
        cr.execute(
            """
            UPDATE account_move
               SET invoicexpress_remote_doc_type = invoicexpress_doc_type
             WHERE l10n_pt_doc_id IS NOT NULL
               AND invoicexpress_doc_type IS NOT NULL
            """
        )
    # Doc types stored by earlier 20.0 revisions use the InvoiceXpress
    # vocabulary; remap them to AT codes wherever they survived.
    for old, new in DOC_TYPE_MAP.items():
        cr.execute(
            """
            UPDATE account_move
               SET l10n_pt_doc_type = %s
             WHERE l10n_pt_doc_provider_id = %s
               AND l10n_pt_doc_type = %s
            """,
            (new, provider_id, old),
        )
    # Existing drafts do not go through the framework's creation defaults;
    # derive the type with the adapter rules, including debit notes.
    debit_condition = (
        "WHEN move.move_type = 'out_invoice'"
        " AND move.debit_origin_id IS NOT NULL THEN 'ND'"
        if column_exists(cr, "account_move", "debit_origin_id")
        else ""
    )
    cr.execute(
        f"""
        UPDATE account_move AS move
           SET l10n_pt_doc_type = CASE
               WHEN move.move_type = 'out_refund' THEN 'NC'
               {debit_condition}
               WHEN journal.invoicexpress_doc_type = 'invoice' THEN 'FT'
               WHEN journal.invoicexpress_doc_type = 'invoice_receipt' THEN 'FR'
               WHEN journal.invoicexpress_doc_type = 'simplified_invoice' THEN 'FS'
               ELSE NULL
           END
          FROM account_journal AS journal
         WHERE move.journal_id = journal.id
           AND move.move_type IN ('out_invoice', 'out_refund')
           AND move.state = 'draft'
           AND move.l10n_pt_doc_id IS NULL
           AND move.l10n_pt_doc_provider_id = %s
           AND journal.l10n_pt_doc_provider_id = %s
        """,
        (provider_id, provider_id),
    )
    cr.execute(
        """
        UPDATE account_move
           SET l10n_pt_doc_number = name
         WHERE l10n_pt_doc_provider_id = %s
           AND l10n_pt_doc_id IS NOT NULL
           AND l10n_pt_doc_number IS NULL
           AND state = 'posted'
           AND name <> '/'
    """,
        (provider_id,),
    )
    # Register already-issued documents so the fiscal registry and its
    # preview links keep working after the provider switch.
    if column_exists(cr, "account_move", "invoicexpress_permalink"):
        cr.execute(
            """
            SELECT id, invoicexpress_permalink
              FROM account_move
             WHERE l10n_pt_doc_provider_id = %s
               AND l10n_pt_doc_id IS NOT NULL
               AND l10n_pt_doc_id <> ''
            """,
            (provider_id,),
        )
    else:
        cr.execute(
            """
            SELECT id, NULL
              FROM account_move
             WHERE l10n_pt_doc_provider_id = %s
               AND l10n_pt_doc_id IS NOT NULL
               AND l10n_pt_doc_id <> ''
            """,
            (provider_id,),
        )
    permalinks = dict(cr.fetchall())
    FiscalDocument = env["l10n_pt.fiscal.document"].sudo()
    valid_doc_types = {
        code for code, _label in FiscalDocument._selection_l10n_pt_doc_type()
    }
    moves = env["account.move"].browse(list(permalinks))
    for move in moves:
        if move.l10n_pt_doc_type not in valid_doc_types:
            continue
        FiscalDocument._register_document(
            {
                "provider": provider.code,
                "company_id": move.company_id.id,
                "doc_type": move.l10n_pt_doc_type,
                "document_kind": "invoice",
                "remote_id": str(move.l10n_pt_doc_id),
                "name": move.l10n_pt_doc_number or move.name or False,
                "date": move.invoice_date or move.date,
                "currency_id": move.currency_id.id,
                "amount_total": move.amount_total,
                "preview_url": permalinks.get(move.id) or False,
            },
            source=move,
        )
