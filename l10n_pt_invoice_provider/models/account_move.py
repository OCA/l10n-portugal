# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging

from odoo import api, exceptions, fields, models

from odoo.addons.account.tools.after_commit import after_commit

_logger = logging.getLogger(__name__)


class AccountMove(models.Model):
    _name = "account.move"
    _inherit = ("account.move", "l10n_pt.invoice.document.mixin")

    l10n_pt_doc_email_enabled = fields.Boolean(
        compute="_compute_l10n_pt_doc_email_enabled"
    )
    # Snapshot fields: provider and type are set at creation (or by an explicit
    # journal-provider refresh) instead of being recomputed from the journal.
    l10n_pt_doc_provider_id = fields.Many2one(compute=None)
    l10n_pt_doc_type = fields.Char(compute=None)

    @api.depends("move_type", "journal_id", "l10n_pt_doc_provider_id")
    def _compute_l10n_pt_doc_enabled(self):
        for move in self:
            provider = move._l10n_pt_provider()
            move.l10n_pt_doc_enabled = (
                move.is_sale_document()
                and provider is not None
                and bool(provider.is_available(move.journal_id))
            )

    def _compute_l10n_pt_doc_email_enabled(self):
        for move in self:
            provider = move._l10n_pt_provider()
            move.l10n_pt_doc_email_enabled = bool(
                move.l10n_pt_doc_enabled
                and provider is not None
                and provider.can_email_document(move.journal_id)
            )

    def _compute_payment_state(self):
        # payment_state is a stored computed field: its transitions never pass
        # through write(), so the settle hook lives here. The provider call is
        # deferred to after commit — the remote side must only hear about a
        # payment that actually persisted.
        previous = {move.id: move.payment_state for move in self}
        res = super()._compute_payment_state()
        for move in self:
            if move.payment_state == "paid" and previous.get(move.id) != "paid":
                move._l10n_pt_settle_document()
        return res

    @api.depends("restrict_mode_hash_table", "state")
    def _compute_show_reset_to_draft_button(self):
        res = super()._compute_show_reset_to_draft_button()
        # Provider generated documents can't be set to Draft
        self.filtered("l10n_pt_doc_id").write({"show_reset_to_draft_button": False})
        return res

    def action_l10n_pt_view_document(self):
        """Open the issued document's PDF, falling back to the provider link.

        Fetching the provider PDF on demand is the backfill path when the
        Confirm-time sync could not retrieve it.
        """
        attachment = None
        if self._l10n_pt_requires_provider_pdf():
            try:
                attachment = self._l10n_pt_ensure_document_pdf()
            except exceptions.UserError as error:
                # PDF unavailable: the provider link below is the fallback.
                _logger.info("Provider PDF unavailable for %s: %s", self.name, error)
        if attachment:
            return {
                "type": "ir.actions.act_url",
                "url": f"/web/content/{attachment.id}",
                "target": "new",
            }
        action = super().action_l10n_pt_view_document()
        if action:
            return action
        if self.invoice_pdf_report_id:
            return {
                "type": "ir.actions.act_url",
                "url": f"/web/content/{self.invoice_pdf_report_id.id}",
                "target": "new",
            }
        if self._l10n_pt_requires_provider_pdf():
            # Issued document, no PDF and no provider link: tell the user
            # instead of letting the button silently do nothing.
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": self.env._("Legal document unavailable"),
                    "message": self.env._(
                        "The certified document could not be opened: its PDF "
                        "is unavailable and the provider has no link for it."
                    ),
                    "type": "warning",
                },
            }

    def _l10n_pt_requires_provider_pdf(self):
        self.ensure_one()
        return (
            self.state == "posted"
            and self.is_sale_document()
            and bool(self.l10n_pt_doc_provider_id or self.l10n_pt_doc_id)
        )

    def _l10n_pt_print_as_proforma(self):
        self.ensure_one()
        return (
            self.state == "posted"
            and self.move_type == "out_invoice"
            and self.journal_id.country_code == "PT"
            and not self._l10n_pt_requires_provider_pdf()
        )

    def _l10n_pt_stored_document_pdf(self):
        """Return the stored provider PDF; never calls the provider API.

        Issuance (Confirm) fetches the PDF best-effort and View Document
        fetches on demand; every other consumer only reads what is stored.
        """
        self.ensure_one()
        if not self.l10n_pt_doc_id:
            raise exceptions.UserError(
                self.env._(
                    "The legal document has not been issued. "
                    "Issue it before printing or sending it."
                )
            )
        if attachment := self.invoice_pdf_report_id:
            return attachment
        raise exceptions.UserError(
            self.env._(
                "The legal document PDF has not been retrieved yet. "
                "Open the legal document to fetch it, then try again."
            )
        )

    def _l10n_pt_ensure_document_pdf(self):
        self.ensure_one()
        if not self.l10n_pt_doc_id:
            raise exceptions.UserError(
                self.env._(
                    "The legal document has not been issued. "
                    "Issue it before printing or sending it."
                )
            )
        if attachment := self.invoice_pdf_report_id:
            return attachment
        provider = self._l10n_pt_provider()
        if provider is None and self.l10n_pt_doc_provider_id:
            raise exceptions.UserError(
                self.env._(
                    "The legal document provider %(code)s is not installed. "
                    "Reinstall it to retrieve the PDF.",
                    code=self.l10n_pt_doc_provider_id.code,
                )
            )
        try:
            content = provider.get_document_pdf(self) if provider is not None else None
        except exceptions.UserError:
            raise
        except Exception:
            # Provider bugs or unexpected payloads must surface as a clean
            # "unavailable" error, not a 500.
            _logger.exception(
                "Legal document PDF fetch failed for %s", self.display_name
            )
            content = None
        if not isinstance(content, bytes) or not content.startswith(b"%PDF-"):
            raise exceptions.UserError(
                self.env._("The legal document PDF is unavailable. Try again later.")
            )
        attachment = self.env["ir.attachment"].create(
            {
                "name": "%s.pdf" % (self.l10n_pt_doc_number or self.l10n_pt_doc_id),
                "res_model": self._name,
                "res_id": self.id,
                "res_field": "invoice_pdf_report_file",
                "mimetype": "application/pdf",
                "raw": content,
            }
        )
        self.invalidate_recordset(["invoice_pdf_report_id", "invoice_pdf_report_file"])
        return attachment

    def _get_invoice_legal_documents(self, filetype, allow_fallback=False):
        if filetype == "pdf" and self._l10n_pt_requires_provider_pdf():
            self._l10n_pt_stored_document_pdf()
        return super()._get_invoice_legal_documents(
            filetype, allow_fallback=allow_fallback
        )

    def _get_invoice_legal_documents_all(self, allow_fallback=False):
        if self._l10n_pt_requires_provider_pdf():
            self._l10n_pt_stored_document_pdf()
        return super()._get_invoice_legal_documents_all(allow_fallback=allow_fallback)

    @api.model_create_multi
    def create(self, vals_list):
        moves = super().create(vals_list)
        # Snapshot the journal defaults after super(): core resolves the
        # default journal during create, so journal_id is only final here.
        for move, vals in zip(moves, vals_list, strict=True):
            if not move.is_sale_document():
                continue
            context = self.env.context
            # Forms serialize empty provider fields, so only truthy values count
            # as explicit overrides; falsy entries still take the journal default.
            journal_provider = move.journal_id.l10n_pt_doc_provider_id
            if (
                not vals.get("l10n_pt_doc_provider_id")
                and "default_l10n_pt_doc_provider_id" not in context
                and move.l10n_pt_doc_provider_id != journal_provider
            ):
                move.l10n_pt_doc_provider_id = journal_provider
            if (
                not vals.get("l10n_pt_doc_type")
                and "default_l10n_pt_doc_type" not in context
                and (provider := move._l10n_pt_provider()) is not None
            ):
                doc_type = provider.get_document_type(move)
                if move.l10n_pt_doc_type != doc_type:
                    move.l10n_pt_doc_type = doc_type
        return moves

    def button_cancel(self):
        # Void the remote legal document before cancelling locally; a
        # cancelled move can never be reconfirmed, so the provider call
        # must succeed first or nothing changes. Providers are all resolved
        # upfront so a missing adapter cannot leave earlier documents voided
        # while a later one blocks the batch; a provider failure mid-loop is
        # covered by requiring cancel_document to be idempotent.
        if self.filtered(lambda move: move.state == "cancel"):
            # Core rejects the whole batch on already-cancelled moves; fail
            # before any remote call for the same reason.
            raise exceptions.UserError(
                self.env._("Only draft journal entries can be cancelled.")
            )
        providers = []
        for doc in self.filtered("l10n_pt_doc_id"):
            provider = doc._l10n_pt_provider()
            if provider is None:
                # An issued document always had a provider; if it cannot be
                # resolved now, voiding remotely is impossible — block rather
                # than orphan the remote document with a local cancel.
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider %(code)s for %(doc)s is "
                        "not installed. Reinstall it to cancel the document.",
                        code=doc.l10n_pt_doc_provider_id.code or "?",
                        doc=doc.display_name,
                    )
                )
            providers.append((doc, provider))
        for doc, provider in providers:
            provider.cancel_document(doc)
        # Core resets posted moves to draft inside button_cancel; allow that
        # internal transition for issued documents via a context flag.
        return super(
            AccountMove, self.with_context(l10n_pt_doc_cancel=True)
        ).button_cancel()

    def button_draft(self):
        # Provider documents are final; the only draft transition allowed is
        # the internal reset core performs inside button_cancel.
        if not self.env.context.get("l10n_pt_doc_cancel") and self.filtered(
            "l10n_pt_doc_id"
        ):
            raise exceptions.UserError(
                self.env._("Invoices with a legal document cannot be reset to draft.")
            )
        return super().button_draft()

    def _post(self, soft=True):
        # The stored provider must match the journal's when a move is actually
        # posted, before any provider request; soft posting only checks moves
        # that are due, not future-dated ones queued for later.
        today = fields.Date.context_today(self) if soft else None
        for move in self:
            if not (
                move.state == "draft"
                and move.is_sale_document()
                and (not soft or not move.date or move.date <= today)
            ):
                continue
            if (
                move.journal_id.country_code == "PT"
                and move.l10n_pt_doc_provider_id
                != move.journal_id.l10n_pt_doc_provider_id
            ):
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider on %(invoice)s does not match "
                        "the provider configured on journal %(journal)s.",
                        invoice=move.display_name,
                        journal=move.journal_id.display_name,
                    )
                )
            if (
                move.l10n_pt_doc_provider_id
                and not move.l10n_pt_doc_id
                and move._l10n_pt_provider() is None
            ):
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider %(code)s is not installed.",
                        code=move.l10n_pt_doc_provider_id.code,
                    )
                )
            if (
                move.l10n_pt_doc_enabled
                and not move.l10n_pt_doc_id
                and not move.l10n_pt_doc_type
            ):
                # l10n_pt_create_document would fail after posting; catch it
                # here so no remote document is issued for a doomed batch.
                raise exceptions.UserError(
                    self.env._(
                        "Document %(doc)s is missing the legal document type!",
                        doc=move.display_name,
                    )
                )
        res = super()._post(soft=soft)
        # Only the records actually posted get a legal document:
        # scheduled invoices are skipped until they post for real.
        for doc in res:
            if doc.l10n_pt_doc_enabled and not doc.l10n_pt_doc_id:
                doc.l10n_pt_create_document()
                doc._l10n_pt_sync_document_pdf()
        return res

    def _l10n_pt_sync_document_pdf(self):
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                self._l10n_pt_ensure_document_pdf()
        except Exception as error:  # noqa: BLE001 - best-effort sync
            # Issuance succeeded; Print or Send can retry PDF retrieval. This
            # sync is best-effort, so any provider failure — not only
            # UserError — must not roll back the posting.
            _logger.info(
                "Provider PDF unavailable for %s: %s", self.display_name, error
            )

    @after_commit
    def _l10n_pt_settle_document(self):
        self.ensure_one()
        if not self.l10n_pt_doc_id:
            return
        provider = self._l10n_pt_provider()
        if provider is not None:
            provider.settle_document(self)
