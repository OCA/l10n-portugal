# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import logging
from typing import ClassVar

from odoo import api, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class AccountPayment(models.Model):
    _name = "account.payment"
    _inherit = ("account.payment", "l10n_pt.fiscal.provider.mixin")

    # AT document types a payment receipt (RG) can liquidate: invoices
    # and debit notes. FR/FS are paid at issuance and NC is a credit,
    # so none of them ever appear on a receipt.
    _l10n_pt_receipt_doc_types: ClassVar[tuple] = ("FT", "ND")

    @api.depends(
        "journal_id.l10n_pt_doc_provider_id",
        "invoice_ids",
        "invoice_ids.journal_id.l10n_pt_doc_provider_id",
    )
    def _compute_l10n_pt_doc_provider_id(self):
        # Unlike moves, payments resolve the provider live: the receipt
        # belongs to the invoice's provider when the payment settles
        # sales documents, and standalone payments fall back to their
        # own (bank) journal's provider.
        for payment in self:
            payment.l10n_pt_doc_provider_id = (
                payment._l10n_pt_fiscal_journal().l10n_pt_doc_provider_id
            )

    @api.depends("payment_type", "l10n_pt_doc_provider_id")
    def _compute_l10n_pt_doc_type(self):
        # The provider only resolves once reconciliation links the
        # fiscal journal; recompute when it does instead of keeping the
        # create-time value.
        return super()._compute_l10n_pt_doc_type()

    @api.depends(
        "payment_type",
        "l10n_pt_doc_provider_id",
        "l10n_pt_doc_type",
        "journal_id",
        "invoice_ids",
    )
    def _compute_l10n_pt_doc_enabled(self):
        # Only inbound payments can carry a receipt; a provider that
        # cannot type the payment (``l10n_pt_doc_type`` empty) keeps
        # the whole flow disabled. Whether a given payment actually
        # has documents to receipt is the provider's call — issuance
        # happens at reconciliation, after posting.
        for payment in self:
            provider = payment._l10n_pt_provider()
            payment.l10n_pt_doc_enabled = bool(
                payment.payment_type == "inbound"
                and payment.l10n_pt_doc_type
                and provider is not None
                and provider.active
                and provider._is_available(payment._l10n_pt_fiscal_journal())
            )

    def action_post(self):
        res = super().action_post()
        # Confirming the payment issues its receipt; ``l10n_pt_doc_enabled``
        # already requires a typed provider, so providers without payment
        # support stay inert.
        for payment in self.filtered(
            lambda p: p.l10n_pt_doc_enabled and not p.l10n_pt_doc_id
        ):
            payment.l10n_pt_create_document()
        return res

    def write(self, vals):
        # Leaving the paid lifecycle voids the issued document first:
        # draft reset, cancel and reject all end the receipt's validity,
        # and a provider failure must block the transition. A draft
        # reset also clears the document identity so reposting issues a
        # fresh document; the voided remote id stays on the fiscal
        # registry row for the audit trail.
        if vals.get("state") in ("draft", "canceled", "rejected"):
            self._l10n_pt_void_documents()
            if vals.get("state") == "draft":
                self.filtered("l10n_pt_doc_id").write(
                    {
                        "l10n_pt_doc_id": False,
                        "l10n_pt_doc_number": False,
                    }
                )
        return super().write(vals)

    # Sources with fiscal documents are part of the audit trail and
    # cannot be deleted; refusing here is the point of the override.
    # pylint: disable=no-raise-unlink
    def unlink(self):
        # Payments with fiscal documents are part of the audit trail:
        # they cannot be deleted, not even after cancellation.
        if self.env["l10n_pt.fiscal.document"]._documents_for_refs(
            [f"{payment._name},{payment.id}" for payment in self]
        ):
            raise UserError(
                self.env._("Payments with a fiscal document cannot be deleted.")
            )
        return super().unlink()

    def action_print_receipt(self):
        # Issued receipts print the stored provider PDF; fetch it on
        # demand like invoice Print does, falling back to the marked
        # uncertified render when the provider cannot serve it.
        for payment in self.filtered("l10n_pt_doc_id"):
            try:
                payment._l10n_pt_ensure_document_pdf()
            except Exception as error:  # noqa: BLE001 - best-effort sync
                _logger.info(
                    "Provider PDF unavailable for %s: %s",
                    payment.display_name,
                    error,
                )
        return super().action_print_receipt()

    def _l10n_pt_fiscal_journal(self):
        """Journal providing the fiscal configuration for this payment.

        A payment settling sales documents uses the invoice journal's
        provider; the first linked document with a configured provider
        wins when several are present. Standalone payments fall back to
        their own journal, which then needs a provider configured.
        Reconciled documents count as linked even before
        ``matched_payment_ids`` catches up — the register wizard
        reconciles after posting, when receipts are issued.
        """
        self.ensure_one()
        settled = self.invoice_ids | self.env["account.move"].browse(
            [move.id for move in self._l10n_pt_reconciled_amounts()]
        )
        invoice = settled.filtered(
            lambda m: m.is_sale_document() and m.journal_id.l10n_pt_doc_provider_id
        ).sorted("id")[:1]
        return invoice.journal_id or self.journal_id

    def _l10n_pt_reconciled_amounts(self):
        """Return ``{move: amount}`` reconciled against this payment.

        Amounts come from the partial reconciles on the payment's
        receivable/payable lines, expressed in each counterpart move's
        currency, so partial payments allocate correctly. Write-off and
        exchange-difference lines sit on other accounts and never count
        as money applied to a document.
        """
        self.ensure_one()
        if not self.move_id:
            return {}
        valid_types = self.env["account.payment"]._get_valid_payment_account_types()
        payment_lines = self.move_id.line_ids.filtered(
            lambda line: line.account_id.account_type in valid_types
        )
        if not payment_lines:
            return {}
        partials = self.env["account.partial.reconcile"].search(
            [
                "|",
                ("debit_move_id", "in", payment_lines.ids),
                ("credit_move_id", "in", payment_lines.ids),
            ]
        )
        amounts = {}
        for partial in partials:
            debit, credit = partial.debit_move_id, partial.credit_move_id
            if debit in payment_lines:
                counterpart, amount = credit, partial.credit_amount_currency
            elif credit in payment_lines:
                counterpart, amount = debit, partial.debit_amount_currency
            else:
                continue
            move = counterpart.move_id
            if (
                move == self.move_id
                or not move.is_sale_document()
                or move.state != "posted"
            ):
                continue
            amounts[move] = amounts.get(move, 0.0) + amount
        return amounts

    def _l10n_pt_receipt_lines(self):
        """Return ``{move: amount}`` the payment's receipt must liquidate.

        Only posted sale documents carrying an issued fiscal document
        from the payment's own provider qualify; the amounts are the
        reconciled applications computed by ``_l10n_pt_reconciled_amounts``.
        """
        self.ensure_one()
        provider = self._l10n_pt_provider()
        if provider is None:
            return {}
        return {
            move: amount
            for move, amount in self._l10n_pt_reconciled_amounts().items()
            if move.l10n_pt_doc_id
            and move.l10n_pt_doc_type in self._l10n_pt_receipt_doc_types
            and move.l10n_pt_doc_provider_id == provider
            and amount > 0
        }

    def _l10n_pt_ensure_document_pdf(self):
        """Return the stored provider PDF, fetching and caching it.

        Unlike moves, payments have no binary PDF field: the attachment
        hangs off the payment record and the fiscal registry row links
        it, so Print and registry consumers share the same bytes.
        """
        self.ensure_one()
        if not self.l10n_pt_doc_id:
            raise UserError(
                self.env._(
                    "The legal document has not been issued. "
                    "Issue it before printing or sending it."
                )
            )
        fiscal_document = self._l10n_pt_latest_fiscal_document()
        if fiscal_document and fiscal_document.pdf_attachment_id:
            return fiscal_document.pdf_attachment_id
        # A registry row may be missing (its write is best-effort), so
        # also reuse a previously stored attachment instead of stacking
        # a new PDF on every print.
        attachment = self.env["ir.attachment"].search(
            [
                ("res_model", "=", self._name),
                ("res_id", "=", self.id),
                ("name", "=", f"{self.l10n_pt_doc_number or self.l10n_pt_doc_id}.pdf"),
            ],
            limit=1,
        )
        if attachment:
            if fiscal_document and not fiscal_document.pdf_attachment_id:
                fiscal_document.sudo().write({"pdf_attachment_id": attachment.id})
            return attachment
        provider = self._l10n_pt_provider()
        if provider is None:
            raise UserError(
                self.env._(
                    "The legal document provider %(code)s is not installed. "
                    "Reinstall it to retrieve the PDF.",
                    code=self.l10n_pt_doc_provider_id.code,
                )
            )
        content = provider._get_fiscal_document_pdf(self)
        if not isinstance(content, bytes) or not content.startswith(b"%PDF-"):
            raise UserError(
                self.env._("The legal document PDF is unavailable. Try again later.")
            )
        attachment = self.env["ir.attachment"].create(
            {
                "name": "%s.pdf" % (self.l10n_pt_doc_number or self.l10n_pt_doc_id),
                "res_model": self._name,
                "res_id": self.id,
                "mimetype": "application/pdf",
                "raw": content,
            }
        )
        if fiscal_document:
            fiscal_document.sudo().write({"pdf_attachment_id": attachment.id})
        return attachment

    def _l10n_pt_void_documents(self):
        # Providers are all resolved upfront so a missing adapter cannot
        # leave earlier documents voided while a later one blocks the
        # batch; a provider failure mid-loop is covered by requiring
        # _cancel_fiscal_document to be idempotent.
        providers = []
        for payment in self.filtered("l10n_pt_doc_id"):
            provider = payment._l10n_pt_provider()
            if provider is None:
                # An issued document always had a provider; if it cannot
                # be resolved now, voiding remotely is impossible — block
                # rather than orphan the remote document.
                raise UserError(
                    self.env._(
                        "The legal document provider %(code)s for %(doc)s is "
                        "not installed. Reinstall it to cancel the document.",
                        code=payment.l10n_pt_doc_provider_id.code or "?",
                        doc=payment.display_name,
                    )
                )
            providers.append((payment, provider))
        for payment, provider in providers:
            provider._cancel_fiscal_document(payment)
            payment._l10n_pt_store_cancel_audit()
            payment._l10n_pt_refresh_fiscal_document_pdf()
