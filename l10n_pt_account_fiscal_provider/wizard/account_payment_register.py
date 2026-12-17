# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, fields, models


class AccountPaymentRegister(models.TransientModel):
    _inherit = "account.payment.register"

    # The receipt (RG) series picked here is written onto every payment
    # the wizard creates; payments settling invoices resolve the fiscal
    # journal the same way ``account.payment._l10n_pt_fiscal_journal``
    # does — the first sale document's journal provider wins, the
    # payment journal is the fallback.
    l10n_pt_doc_provider_id = fields.Many2one(
        "l10n_pt.fiscal.provider",
        compute="_compute_l10n_pt_doc_provider_id",
    )
    l10n_pt_doc_series_enabled = fields.Boolean(
        compute="_compute_l10n_pt_doc_series_enabled"
    )
    l10n_pt_doc_series_id = fields.Many2one(
        "l10n_pt.fiscal.series",
        string="Receipt Series",
        copy=False,
        ondelete="restrict",
        check_company=True,
        help="Fiscal series the payment receipt is issued on. Empty uses "
        "the provider default resolution.",
    )

    @api.model
    def default_get(self, fields):
        res = super().default_get(fields)
        # Wizard dialogs render from default_get and only create the
        # transient record when the button is clicked, so the series
        # prefill must happen here to be visible; create() repeats it
        # for paths that skip default_get.
        if "l10n_pt_doc_series_id" not in fields or res.get("l10n_pt_doc_series_id"):
            return res
        # ``line_ids`` is not a view field, so default_get only fills
        # it when explicitly requested; read the source documents
        # from the context like the core default does.
        active_model = self.env.context.get("active_model")
        active_ids = self.env.context.get("active_ids", [])
        if active_model == "account.move":
            moves = self.env["account.move"].browse(active_ids)
        elif active_model == "account.move.line":
            moves = self.env["account.move.line"].browse(active_ids).move_id
        else:
            return res
        if not any(move.move_type in ("out_invoice", "out_receipt") for move in moves):
            return res
        invoice = moves.filtered(
            lambda move: (
                move.is_sale_document() and move.journal_id.l10n_pt_doc_provider_id
            )
        ).sorted("id")[:1]
        journal = invoice.journal_id or self.env["account.journal"].browse(
            res.get("journal_id") or 0
        )
        provider = journal.l10n_pt_doc_provider_id
        if (
            provider
            and provider.active
            and provider._is_available(journal)
            and (series := journal._l10n_pt_doc_series("RG"))
            and series.provider_id == provider
        ):
            res["l10n_pt_doc_series_id"] = series.id
        return res

    @api.model_create_multi
    def create(self, vals_list):
        wizards = super().create(vals_list)
        for wizard in wizards:
            # The fiscal journal's receipt pin prefills the picker;
            # reconciliation still requires the field to be filled.
            if wizard.l10n_pt_doc_series_id or not wizard.l10n_pt_doc_series_enabled:
                continue
            series = wizard._l10n_pt_fiscal_journal()._l10n_pt_doc_series("RG")
            if series and series.provider_id == wizard.l10n_pt_doc_provider_id:
                wizard.l10n_pt_doc_series_id = series
        return wizards

    def _l10n_pt_fiscal_journal(self):
        """Journal the created payments will resolve as fiscal journal."""
        self.ensure_one()
        invoice = self.line_ids.move_id.filtered(
            lambda move: (
                move.is_sale_document() and move.journal_id.l10n_pt_doc_provider_id
            )
        ).sorted("id")[:1]
        return invoice.journal_id or self.journal_id

    @api.depends("line_ids", "journal_id", "payment_type")
    def _compute_l10n_pt_doc_provider_id(self):
        for wizard in self:
            provider = self.env["l10n_pt.fiscal.provider"]
            if wizard.payment_type == "inbound":
                provider = wizard._l10n_pt_fiscal_journal().l10n_pt_doc_provider_id
            wizard.l10n_pt_doc_provider_id = provider

    @api.depends(
        "l10n_pt_doc_provider_id",
        "line_ids",
        "journal_id",
        "payment_type",
    )
    def _compute_l10n_pt_doc_series_enabled(self):
        for wizard in self:
            provider = wizard.l10n_pt_doc_provider_id
            wizard.l10n_pt_doc_series_enabled = bool(
                wizard.payment_type == "inbound"
                and provider
                and provider.active
                and provider._is_available(wizard._l10n_pt_fiscal_journal())
                and provider._auto_create_payment_receipts(
                    wizard._l10n_pt_fiscal_journal()
                )
            )

    def _create_payment_vals_from_wizard(self, batch_result):
        # The series pick travels into payment creation so the receipt
        # issued at reconciliation uses it; a provider mismatch is
        # ignored by ``_l10n_pt_doc_series_for``.
        vals = super()._create_payment_vals_from_wizard(batch_result)
        if self.l10n_pt_doc_series_id:
            vals["l10n_pt_doc_series_id"] = self.l10n_pt_doc_series_id.id
        return vals

    def _create_payment_vals_from_batch(self, batch_result):
        vals = super()._create_payment_vals_from_batch(batch_result)
        if self.l10n_pt_doc_series_id:
            vals["l10n_pt_doc_series_id"] = self.l10n_pt_doc_series_id.id
        return vals
