# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import logging
import os
from typing import ClassVar

from odoo import Command, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_date
from odoo.tools.pdf import merge_pdf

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
        # support stay inert. Providers can also opt out of automatic
        # receipt creation for the payment's fiscal journal.
        for payment in self.filtered(
            lambda p: p.l10n_pt_doc_enabled and not p.l10n_pt_doc_id
        ):
            provider = payment._l10n_pt_provider()
            if provider is not None and (
                not provider._auto_create_payment_receipts(
                    payment._l10n_pt_fiscal_journal()
                )
                or provider.receipt_policy != "automatic"
            ):
                continue
            payment.l10n_pt_create_document()
            payment._l10n_pt_poll_document_pdf()
        return res

    def action_l10n_pt_issue_receipt(self):
        """Explicitly issue the payment's receipt fiscal document.

        The manual counterpart of the automatic issuance at posting and
        reconciliation — always available when the payment is enabled
        for fiscal documents and carries none yet, whatever the
        provider's receipt policy. Explicit issuance is a deliberate
        action, so the certified PDF is polled right away.
        """
        for payment in self:
            if payment.l10n_pt_doc_id or not payment.l10n_pt_doc_enabled:
                continue
            payment.l10n_pt_create_document()
            payment._l10n_pt_poll_document_pdf()
        return True

    def _l10n_pt_check_printable_receipt(self):
        """Enforce the provider's receipt policy before printing.

        Manual mode blocks printing until a receipt is issued; On Print
        mode issues best-effort — a failed issuance never blocks the
        printout. Payments already carrying a receipt print unchanged.
        """
        for payment in self.filtered(
            lambda p: p.l10n_pt_doc_enabled and not p.l10n_pt_doc_id
        ):
            provider = payment._l10n_pt_provider()
            policy = provider.receipt_policy if provider is not None else "automatic"
            if policy == "manual":
                raise UserError(
                    self.env._(
                        "%(doc)s has no issued receipt. Use the Issue Receipt"
                        " button before printing.",
                        doc=payment.display_name,
                    )
                )
            if policy == "on_print":
                try:
                    with self.env.cr.savepoint():
                        payment.l10n_pt_create_document()
                        payment._l10n_pt_poll_document_pdf()
                except Exception as error:  # noqa: BLE001 - best-effort issuance
                    _logger.info(
                        "Print-time receipt issuance failed for %s: %s",
                        payment.display_name,
                        error,
                    )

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
        self._l10n_pt_check_printable_receipt()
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

    def action_l10n_pt_cancel(self):
        # Issued receipts annul remotely with a user-provided reason;
        # the wizard collects it and forwards it through the context.
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Cancel"),
            "res_model": "l10n_pt.payment.cancel",
            "view_mode": "form",
            "target": "new",
            "context": {"default_payment_ids": [Command.set(self.ids)]},
        }

    def action_l10n_pt_print_pdf(self):
        """Download the receipt PDF: every valid receipt fiscal document
        of the payment, merged into a single PDF when there are several."""
        self.ensure_one()
        self._l10n_pt_check_printable_receipt()
        attachment = self._l10n_pt_ensure_receipts_pdf()
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{attachment.id}?download=true",
            "target": "self",
        }

    def _l10n_pt_ensure_receipts_pdf(self):
        """Return the receipt print attachment, fetching provider PDFs.

        A payment settling several invoices carries one receipt per
        invoice; the valid registry rows each get their provider PDF
        cached and the print merges them into a single attachment,
        pinned as the record's main attachment for the form preview.
        Fully voided payments print the annulled copies instead.
        """
        self.ensure_one()
        rows = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [
                    ("related_ref", "=", f"{self._name},{self.id}"),
                    ("document_kind", "=", "receipt"),
                    ("state", "in", ("done", "cancel")),
                ]
            )
        )
        valid = rows.filtered(lambda doc: doc.state == "done")
        rows = valid or rows
        if not rows:
            # Registry rows are written best-effort; a payment without
            # them falls back to the single document pointer.
            return self._l10n_pt_ensure_document_pdf()
        attachments = [self._l10n_pt_ensure_row_pdf(row) for row in rows]
        if len(attachments) == 1:
            attachment = attachments[0]
        else:
            content = merge_pdf([item.raw for item in attachments])
            attachment = self._l10n_pt_cached_pdf_attachment(
                f"{self.name}-receipts.pdf"
            )
            if attachment:
                if attachment.raw != content:
                    attachment.raw = content
            else:
                attachment = self._l10n_pt_create_pdf_attachment(
                    f"{self.name}-receipts.pdf", content
                )
        # The form preview shows the record's main attachment; pin the
        # receipt printout so it is visible without a manual download.
        self._l10n_pt_set_main_attachment(attachment)
        return attachment

    def _l10n_pt_ensure_row_pdf(self, fiscal_document):
        """Return one receipt registry row's cached PDF, fetching it."""
        self.ensure_one()
        if fiscal_document.pdf_attachment_id:
            return fiscal_document.pdf_attachment_id
        name = f"{fiscal_document.name or fiscal_document.remote_id}.pdf"
        attachment = self._l10n_pt_cached_pdf_attachment(name)
        if not attachment:
            content = self._l10n_pt_fetch_document_pdf(
                remote_id=fiscal_document.remote_id
            )
            attachment = self._l10n_pt_create_pdf_attachment(name, content)
        fiscal_document.pdf_attachment_id = attachment
        return attachment

    def _l10n_pt_cached_pdf_attachment(self, name):
        """A previously stored PDF attachment on this payment, by name."""
        self.ensure_one()
        return self.env["ir.attachment"].search(
            [
                ("res_model", "=", self._name),
                ("res_id", "=", self.id),
                ("name", "=", name),
            ],
            limit=1,
        )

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
        self._l10n_pt_check_document_issued()
        fiscal_document = self._l10n_pt_latest_fiscal_document()
        if fiscal_document and fiscal_document.pdf_attachment_id:
            return fiscal_document.pdf_attachment_id
        # A registry row may be missing (its write is best-effort), so
        # also reuse a previously stored attachment instead of stacking
        # a new PDF on every print.
        name = "%s.pdf" % (self.l10n_pt_doc_number or self.l10n_pt_doc_id)
        attachment = self._l10n_pt_cached_pdf_attachment(name)
        if attachment:
            if fiscal_document and not fiscal_document.pdf_attachment_id:
                fiscal_document.sudo().write({"pdf_attachment_id": attachment.id})
            return attachment
        content = self._l10n_pt_fetch_document_pdf(
            remote_id=fiscal_document.remote_id if fiscal_document else None
        )
        attachment = self._l10n_pt_create_pdf_attachment(name, content)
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
            # Live resolution follows the settled invoices, which the
            # cancel unreconciled before this hook ran and may since
            # have moved to another provider; the registry rows record
            # which provider actually issued each receipt.
            provider = (
                payment._l10n_pt_registry_provider() or payment._l10n_pt_provider()
            )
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
            payment._l10n_pt_detach_receipt_pdfs()
            payment._l10n_pt_refresh_fiscal_document_pdf()

    def _l10n_pt_detach_receipt_pdfs(self):
        """Detach the pre-annulment receipt PDFs cached before voiding.

        Voiding makes the provider regenerate the receipt, so the copy
        cached by an earlier Print is stale and must never be served
        again. Mirroring core's invoice detach, the file is kept for
        the audit trail under a "(detached by ...)" name — the rename
        also keeps the name-based cache lookup from rediscovering it —
        and the registry row link is cleared, so the next Print fetches
        the annulled version.
        """
        self.ensure_one()
        rows = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [
                    ("related_ref", "=", f"{self._name},{self.id}"),
                    ("document_kind", "=", "receipt"),
                    ("pdf_attachment_id", "!=", False),
                ]
            )
        )
        attachments = rows.mapped("pdf_attachment_id")
        rows.write({"pdf_attachment_id": False})
        if not rows:
            # Registry rows are written best-effort; without them the
            # cached original is only found by name — detach it too.
            attachments = self._l10n_pt_cached_pdf_attachment(
                f"{self.l10n_pt_doc_number or self.l10n_pt_doc_id}.pdf"
            )
        today = format_date(self.env, fields.Date.context_today(self))
        for attachment in attachments:
            attachment_name, attachment_extension = os.path.splitext(attachment.name)
            attachment.name = self.env._(
                "%(attachment_name)s (detached by %(user)s on "
                "%(date)s)%(attachment_extension)s",
                attachment_name=attachment_name,
                attachment_extension=attachment_extension,
                user=self.env.user.name,
                date=today,
            )
