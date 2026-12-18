# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, exceptions, models


class AccountPartialReconcile(models.Model):
    _inherit = "account.partial.reconcile"

    @api.model_create_multi
    def create(self, vals_list):
        partials = super().create(vals_list)
        # Payment receipts are issued here, not in ``action_post``: the
        # register wizard posts payments before reconciling them, so the
        # settled documents and their amounts only exist once the
        # partial reconciles do. A provider failure rolls the whole
        # reconciliation back, like a failed invoice issuance blocks
        # posting.
        payments = (partials.debit_move_id | partials.credit_move_id).move_id
        payments = payments.origin_payment_id.filtered(
            lambda payment: (
                payment.payment_type == "inbound" and not payment.l10n_pt_doc_id
            )
        )
        if payments:
            # The stored provider/type were computed before the fiscal
            # journal resolved through the new reconciles. Invalidated
            # stored computes only refresh at flush, so recompute them
            # synchronously — issuance below reads them right away.
            payments.invalidate_recordset(
                [
                    "l10n_pt_doc_provider_id",
                    "l10n_pt_doc_type",
                    "l10n_pt_doc_enabled",
                    "l10n_pt_doc_series_enabled",
                ]
            )
            payments._compute_l10n_pt_doc_provider_id()
            payments._compute_l10n_pt_doc_type()
            # Only payments liquidating issued fiscal documents get a
            # receipt; unrelated reconciliations stay silent. Providers
            # can opt out of automatic creation for the fiscal journal.
            payments = payments.filtered(
                lambda payment: (
                    payment._l10n_pt_receipt_lines()
                    and payment._l10n_pt_provider()._auto_create_payment_receipts(
                        payment._l10n_pt_fiscal_journal()
                    )
                    and payment._l10n_pt_provider().receipt_policy == "automatic"
                )
            )
        if payments:
            # A payment liquidating issued fiscal documents needs an
            # explicit Receipt Series pick, like invoices need their
            # Document Series; the journal pin only prefills the
            # default. Raising here rolls the payment posting back
            # too when the register wizard created it in this
            # transaction.
            missing_series = payments.filtered(
                lambda payment: (
                    payment.l10n_pt_doc_series_enabled
                    and not payment.l10n_pt_doc_series_id
                )
            )
            if missing_series:
                raise exceptions.UserError(
                    self.env._(
                        "Payment %(payment)s settles issued fiscal "
                        "documents and requires a Receipt Series to be "
                        "issued through %(provider)s; select one and "
                        "retry.",
                        payment=missing_series[0].display_name,
                        provider=(missing_series[0].l10n_pt_doc_provider_id).name,
                    )
                )
            payments.l10n_pt_create_document()
            for payment in payments:
                payment._l10n_pt_poll_document_pdf()
        return partials
