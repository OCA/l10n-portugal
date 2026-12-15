# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from typing import ClassVar

from odoo import api, exceptions, fields, models


class AccountJournal(models.Model):
    _inherit = "account.journal"

    l10n_pt_doc_provider_id = fields.Many2one(
        "l10n_pt.fiscal.provider",
        string="Legal Document Provider",
        ondelete="restrict",
        help="Legal document service used for documents on this journal.",
    )
    l10n_pt_doc_enabled = fields.Boolean(
        compute="_compute_l10n_pt_doc_enabled",
        help="Set when the selected provider is configured on the company.",
    )
    l10n_pt_doc_series_invoice_id = fields.Many2one(
        "l10n_pt.fiscal.series",
        string="Invoice Series",
        ondelete="restrict",
        domain="[('provider_id', '=', l10n_pt_doc_provider_id), "
        "('company_id', '=', company_id), ('active', '=', True), "
        "('doc_type', 'in', ('FT', 'FR'))]",
        check_company=True,
        help="Default series for invoices; FR (invoice-receipt) series "
        "are accepted as the invoice alternative. Empty resolves the "
        "provider's own default at issuance time.",
    )
    l10n_pt_doc_series_credit_note_id = fields.Many2one(
        "l10n_pt.fiscal.series",
        string="Credit Note Series",
        ondelete="restrict",
        domain="[('provider_id', '=', l10n_pt_doc_provider_id), "
        "('company_id', '=', company_id), ('active', '=', True), "
        "('doc_type', '=', 'NC')]",
        check_company=True,
        help="Default series for credit notes. Empty resolves the "
        "provider's own default at issuance time.",
    )
    l10n_pt_doc_series_debit_note_id = fields.Many2one(
        "l10n_pt.fiscal.series",
        string="Debit Note Series",
        ondelete="restrict",
        domain="[('provider_id', '=', l10n_pt_doc_provider_id), "
        "('company_id', '=', company_id), ('active', '=', True), "
        "('doc_type', '=', 'ND')]",
        check_company=True,
        help="Default series for debit notes. Empty resolves the "
        "provider's own default at issuance time.",
    )
    l10n_pt_doc_series_receipt_id = fields.Many2one(
        "l10n_pt.fiscal.series",
        string="Receipt Series",
        ondelete="restrict",
        domain="[('provider_id', '=', l10n_pt_doc_provider_id), "
        "('company_id', '=', company_id), ('active', '=', True), "
        "('doc_type', '=', 'RG')]",
        check_company=True,
        help="Default series for payment receipts. Empty resolves the "
        "provider's own default at issuance time.",
    )

    # Journal default series slots, keyed by the AT document type they
    # serve. FR (invoice-receipt) shares the invoice slot: it is the
    # receipt alternative to FT, not a separate document family.
    _l10n_pt_doc_series_fields: ClassVar[dict] = {
        "FT": "l10n_pt_doc_series_invoice_id",
        "FR": "l10n_pt_doc_series_invoice_id",
        "NC": "l10n_pt_doc_series_credit_note_id",
        "ND": "l10n_pt_doc_series_debit_note_id",
        "RG": "l10n_pt_doc_series_receipt_id",
    }

    @api.constrains("l10n_pt_doc_provider_id")
    def _check_l10n_pt_doc_provider_country(self):
        # The form hides the provider field on non-PT journals; keep the
        # backend honest for RPC writes too.
        for journal in self.filtered("l10n_pt_doc_provider_id"):
            if journal.country_code != "PT":
                raise exceptions.UserError(
                    self.env._(
                        "Legal document providers can only be set on "
                        "Portuguese journals."
                    )
                )

    @api.constrains(
        "type",
        "l10n_pt_doc_series_invoice_id",
        "l10n_pt_doc_series_credit_note_id",
        "l10n_pt_doc_series_debit_note_id",
        "l10n_pt_doc_series_receipt_id",
    )
    def _check_l10n_pt_doc_series_journal_type(self):
        # Series pins follow the journal's document family: sales
        # journals issue invoices, credit and debit notes — and the
        # receipts settling them; bank journals issue standalone
        # payment receipts. The form hides the other fields; keep RPC
        # writes honest too.
        sale_slots = (
            "l10n_pt_doc_series_invoice_id",
            "l10n_pt_doc_series_credit_note_id",
            "l10n_pt_doc_series_debit_note_id",
        )
        for journal in self:
            if journal.type != "sale" and any(journal[field] for field in sale_slots):
                raise exceptions.UserError(
                    self.env._(
                        "Invoice, credit note and debit note series can "
                        "only be pinned on sales journals; %(journal)s is "
                        "a %(type)s journal.",
                        journal=journal.display_name,
                        type=journal.type,
                    )
                )
            if journal.type not in ("sale", "bank") and (
                journal.l10n_pt_doc_series_receipt_id
            ):
                raise exceptions.UserError(
                    self.env._(
                        "Receipt series can only be pinned on sales or "
                        "bank journals; %(journal)s is a %(type)s journal.",
                        journal=journal.display_name,
                        type=journal.type,
                    )
                )

    @api.depends("l10n_pt_doc_provider_id", "company_id")
    def _compute_l10n_pt_doc_enabled(self):
        for journal in self:
            provider = journal.l10n_pt_doc_provider_id
            journal.l10n_pt_doc_enabled = bool(
                provider
                and provider.code in provider._provider_codes()
                and provider._is_available(journal)
            )

    def _l10n_pt_doc_series(self, doc_type):
        """Return the journal's default series for ``doc_type``.

        Each family slot holds at most one series, so no ambiguity is
        possible; a series only serves documents of its own ``doc_type``
        — an FR series pinned as the invoice default waits for FR
        issuance rather than serving FT documents. Only series of the
        journal's provider and company qualify. Providers revalidate
        the ``remote_code`` against the live API at issuance.
        """
        self.ensure_one()
        field_name = self._l10n_pt_doc_series_fields.get(doc_type)
        if not field_name:
            return self.env["l10n_pt.fiscal.series"]
        series = self[field_name]
        if (
            not series
            or series.provider_id != self.l10n_pt_doc_provider_id
            or series.company_id != self.company_id
            or series.doc_type != doc_type
        ):
            return self.env["l10n_pt.fiscal.series"]
        return series

    def write(self, vals):
        # Provider changes refresh unissued draft documents on the journal;
        # posted, cancelled and issued documents keep their stored values.
        previous = (
            {journal.id: journal.l10n_pt_doc_provider_id.id for journal in self}
            if "l10n_pt_doc_provider_id" in vals
            else {}
        )
        res = super().write(vals)
        for journal in self:
            if (
                journal.id not in previous
                or previous[journal.id] == journal.l10n_pt_doc_provider_id.id
            ):
                continue
            moves = self.env["account.move"].search(
                [
                    ("journal_id", "=", journal.id),
                    ("state", "=", "draft"),
                    ("move_type", "in", ("out_invoice", "out_refund")),
                    ("l10n_pt_doc_id", "=", False),
                    (
                        "l10n_pt_doc_provider_id",
                        "!=",
                        journal.l10n_pt_doc_provider_id.id or False,
                    ),
                ]
            )
            moves.l10n_pt_doc_provider_id = journal.l10n_pt_doc_provider_id
            for move in moves:
                provider = move._l10n_pt_provider()
                move.l10n_pt_doc_type = (
                    provider._get_document_type(move) if provider is not None else False
                )
        return res
