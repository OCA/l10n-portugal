# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import logging
import time

from odoo import api, exceptions, fields, models

_logger = logging.getLogger(__name__)

# Seconds between PDF rendering retries: providers generate documents
# asynchronously and answer 202 until the copy is ready.
_PDF_RETRY_DELAY = 2


class StockPicking(models.Model):
    _name = "stock.picking"
    _inherit = ("stock.picking", "l10n_pt.fiscal.provider.mixin")

    # Snapshot fields: provider and type are set at creation (or by an
    # explicit operation-type refresh) instead of being recomputed.
    l10n_pt_doc_provider_id = fields.Many2one(compute=None)
    l10n_pt_doc_type = fields.Selection(
        selection="_selection_l10n_pt_doc_type", compute=None
    )
    l10n_pt_doc_effective_provider_id = fields.Many2one(
        "l10n_pt.fiscal.provider",
        compute="_compute_l10n_pt_doc_effective_provider",
    )
    l10n_pt_doc_effective_type = fields.Selection(
        selection="_selection_l10n_pt_doc_type",
        compute="_compute_l10n_pt_doc_effective_type",
    )
    l10n_pt_doc_license_plate = fields.Char(
        string="License Plate",
        help="Vehicle plate reported on the transport document "
        "(AT VehicleID in the transport communication).",
    )
    l10n_pt_doc_date = fields.Datetime(
        string="Legal Document Date",
        help="Date reported on the legal document. Empty lets the "
        "provider pick its default (e.g. the scheduled shipping date).",
        copy=False,
    )

    @api.depends(
        "l10n_pt_doc_provider_id",
        "l10n_pt_doc_id",
        "picking_type_id",
        "picking_type_id.l10n_pt_doc_provider_id",
        "state",
    )
    def _compute_l10n_pt_doc_enabled(self):
        for picking in self:
            provider = picking._l10n_pt_effective_provider()
            picking.l10n_pt_doc_enabled = bool(
                provider is not None
                and provider.active
                and provider._is_available(picking.picking_type_id)
            )

    @api.depends(
        "l10n_pt_doc_enabled",
        "l10n_pt_doc_provider_id",
        "l10n_pt_doc_type",
        "l10n_pt_doc_series_id",
        "l10n_pt_doc_id",
        "picking_type_id",
        "picking_type_id.l10n_pt_doc_provider_id",
        "state",
    )
    def _compute_l10n_pt_doc_series_enabled(self):
        # The picker only needs the operation type's provider
        # configured — issuance revalidates availability — and stays
        # visible for a stored pick even after the provider is
        # removed, so the choice can be reviewed or cleared.
        for picking in self:
            provider = picking._l10n_pt_effective_provider()
            picking.l10n_pt_doc_series_enabled = bool(
                picking.l10n_pt_doc_series_id
                or (
                    picking.picking_type_id.l10n_pt_doc_provider_id.active
                    and provider
                    and provider._supports_document_series(picking)
                )
            )

    @api.model_create_multi
    def create(self, vals_list):
        pickings = super().create(vals_list)
        # Snapshot the operation type defaults after super(): the
        # picking type is only final here.
        for picking, vals in zip(pickings, vals_list, strict=True):
            picking_type = picking.picking_type_id
            if not picking_type.l10n_pt_doc_provider_id:
                continue
            context = self.env.context
            # Forms serialize empty provider fields, so only truthy
            # values count as explicit overrides.
            if (
                not vals.get("l10n_pt_doc_provider_id")
                and "default_l10n_pt_doc_provider_id" not in context
                and picking.l10n_pt_doc_provider_id
                != picking_type.l10n_pt_doc_provider_id
            ):
                picking.l10n_pt_doc_provider_id = picking_type.l10n_pt_doc_provider_id
            if (
                not vals.get("l10n_pt_doc_type")
                and "default_l10n_pt_doc_type" not in context
                and (provider := picking._l10n_pt_provider()) is not None
            ):
                doc_type = provider._get_document_type(picking)
                if picking.l10n_pt_doc_type != doc_type:
                    picking.l10n_pt_doc_type = doc_type
            # The operation type's series pin prefills the picker;
            # issuance still validates the pick, so an unpinned type
            # leaves the choice to the provider default.
            if (
                not vals.get("l10n_pt_doc_series_id")
                and picking.l10n_pt_doc_series_enabled
                and (
                    series := picking._l10n_pt_doc_series_for(picking.l10n_pt_doc_type)
                )
                and series.provider_id == picking.l10n_pt_doc_provider_id
            ):
                picking.l10n_pt_doc_series_id = series
        return pickings

    def write(self, vals):
        # Issued documents and linked fiscal documents both block
        # changes that would detach them from their audit trail;
        # corrections go through return pickings.
        res = super().write(vals)
        if {
            "l10n_pt_doc_series_id",
            "l10n_pt_doc_provider_id",
            "l10n_pt_doc_type",
            "picking_type_id",
        } & vals.keys():
            self._l10n_pt_sync_doc_defaults()
        return res

    @api.depends(
        "l10n_pt_doc_provider_id",
        "l10n_pt_doc_id",
        "picking_type_id",
        "picking_type_id.l10n_pt_doc_provider_id",
        "state",
    )
    def _compute_l10n_pt_doc_effective_provider(self):
        for picking in self:
            picking.l10n_pt_doc_effective_provider_id = (
                picking._l10n_pt_effective_provider()
            )

    @api.depends(
        "l10n_pt_doc_effective_provider_id",
        "l10n_pt_doc_series_id",
        "l10n_pt_doc_type",
        "l10n_pt_doc_provider_id",
        "picking_type_id",
        "picking_type_id.l10n_pt_doc_type",
        "l10n_pt_doc_id",
        "state",
    )
    def _compute_l10n_pt_doc_effective_type(self):
        for picking in self:
            provider = picking._l10n_pt_effective_provider()
            picking.l10n_pt_doc_effective_type = (
                provider._get_document_type(picking) if provider else False
            )

    def _l10n_pt_effective_provider(self):
        """Provider that will issue this picking's document.

        The snapshot is the source of truth once a document exists;
        until then an unissued picking follows the operation type's
        current provider, so pickings created or confirmed before the
        type was configured still pick up the fiscal setup.
        """
        self.ensure_one()
        provider = self._l10n_pt_provider()
        if provider or self.l10n_pt_doc_id or self.state == "cancel":
            return provider
        candidate = self.picking_type_id.l10n_pt_doc_provider_id
        if candidate and candidate.code in candidate._provider_codes():
            return candidate
        return self.env["l10n_pt.fiscal.provider"]

    def _l10n_pt_sync_doc_defaults(self):
        """Refresh provider, type and series on unissued pickings.

        ``l10n_pt_doc_type`` is derived, not editable: the provider's
        ``_get_document_type`` maps the picking (operation type,
        direction, series pick) to the AT code. Only pickings that
        were never issued may change; issued and cancelled pickings
        keep their stored values.
        """
        for picking in self.filtered(
            lambda p: not p.l10n_pt_doc_id and p.state != "cancel"
        ):
            picking_type = picking.picking_type_id
            provider = (
                picking._l10n_pt_provider() or picking_type.l10n_pt_doc_provider_id
            )
            doc_type = provider._get_document_type(picking) if provider else False
            new_provider = provider or picking_type.l10n_pt_doc_provider_id
            if picking.l10n_pt_doc_type != doc_type:
                picking.l10n_pt_doc_type = doc_type
            if picking.l10n_pt_doc_provider_id != new_provider:
                picking.l10n_pt_doc_provider_id = new_provider
            if (
                not picking.l10n_pt_doc_series_id
                and picking.l10n_pt_doc_series_enabled
                and (
                    series := picking._l10n_pt_doc_series_for(picking.l10n_pt_doc_type)
                )
                and series.provider_id == picking.l10n_pt_doc_provider_id
            ):
                picking.l10n_pt_doc_series_id = series

    def _l10n_pt_fiscal_series_source(self):
        # Series pins resolve on the operation type — the stock
        # counterpart of the account journal.
        self.ensure_one()
        return self.picking_type_id

    def _l10n_pt_refresh_doc_defaults(self):
        # Called by the operation type when its provider changes;
        # mirrors the journal write() refresh for unissued pickings.
        for picking in self.filtered(
            lambda p: not p.l10n_pt_doc_id and p.state != "cancel"
        ):
            picking_type = picking.picking_type_id
            picking.l10n_pt_doc_provider_id = picking_type.l10n_pt_doc_provider_id
            provider = picking._l10n_pt_provider()
            picking.l10n_pt_doc_type = (
                provider._get_document_type(picking) if provider else False
            )

    def _l10n_pt_check_issue_ready(self):
        """Pre-flight a picking before its legal document is issued.

        Mirrors the ``account.move._post`` checks: the provider snapshot
        must match the operation type, the adapter must be installed,
        the document type must be derivable and a required series must
        be selected. Checks that only apply to the first issuance are
        skipped once ``l10n_pt_doc_id`` is set, so the same method serves
        ``button_validate`` and the manual reissue action.
        """
        self.ensure_one()
        if (
            self.l10n_pt_doc_provider_id
            and self.l10n_pt_doc_provider_id
            != self.picking_type_id.l10n_pt_doc_provider_id
        ):
            raise exceptions.UserError(
                self.env._(
                    "The legal document provider on %(picking)s does "
                    "not match the provider configured on operation "
                    "type %(type)s.",
                    picking=self.display_name,
                    type=self.picking_type_id.display_name,
                )
            )
        if (
            self.l10n_pt_doc_provider_id
            and not self.l10n_pt_doc_id
            and self._l10n_pt_provider() is None
        ):
            raise exceptions.UserError(
                self.env._(
                    "The legal document provider %(code)s is not installed.",
                    code=self.l10n_pt_doc_provider_id.code,
                )
            )
        if (
            self.l10n_pt_doc_enabled
            and not self.l10n_pt_doc_id
            and not self.l10n_pt_doc_type
        ):
            raise exceptions.UserError(
                self.env._(
                    "Document %(doc)s is missing the legal document type!",
                    doc=self.display_name,
                )
            )
        if (
            self.l10n_pt_doc_enabled
            and self.l10n_pt_doc_series_enabled
            and not self.l10n_pt_doc_id
            and not self.l10n_pt_doc_series_id
        ):
            raise exceptions.UserError(
                self.env._(
                    "Document %(doc)s requires a Document Series to "
                    "be issued through %(provider)s; select one "
                    "before validating.",
                    doc=self.display_name,
                    provider=(
                        self.l10n_pt_doc_provider_id
                        or self.picking_type_id.l10n_pt_doc_provider_id
                    ).name,
                )
            )

    def button_validate(self):
        # Pick up operation-type configuration added after the picking
        # was created or confirmed, then pre-flight every picking this
        # call will validate, before any stock move is processed or
        # remote document issued — the same all-or-nothing ordering as
        # account.move._post. Only the automatic guide policy issues at
        # validation; the other modes defer issuance to the explicit
        # action or the print, so validation is not pre-flighted or
        # blocked on fiscal requirements here.
        self._l10n_pt_sync_doc_defaults()
        for picking in self:
            if picking.state in ("done", "cancel"):
                continue
            provider = picking._l10n_pt_provider()
            if provider is not None and provider.guide_policy != "automatic":
                continue
            picking._l10n_pt_check_issue_ready()
            if (
                picking.l10n_pt_doc_enabled
                and not picking.l10n_pt_doc_id
                and provider is not None
            ):
                provider._check_document_before_issue(picking)
        res = super().button_validate()
        # Only the pickings actually validated get a legal document;
        # a backorder wizard defers the rest to a later validation.
        if res is True:
            for picking in self.filtered(
                lambda p: (
                    p.state == "done" and p.l10n_pt_doc_enabled and not p.l10n_pt_doc_id
                )
            ):
                provider = picking._l10n_pt_provider()
                if provider is not None and provider.guide_policy != "automatic":
                    continue
                picking.l10n_pt_create_document()
                picking._l10n_pt_sync_document_pdf()
                picking._l10n_pt_notify_document_issued()
        return res

    def action_l10n_pt_issue_document(self):
        """Issue a legal document for an already validated picking.

        One delivery can produce several transport documents: this is
        the manual counterpart of the ``button_validate`` issuance for
        pickings validated before the provider was configured, and the
        way to issue an additional document afterwards. Each call issues
        one new document through the provider; whether that is allowed
        and how duplicates are told apart is the provider's contract.
        """
        self._l10n_pt_sync_doc_defaults()
        # Validate the whole batch before issuing anything: each
        # issuance consumes a provider-side number, so a late failure
        # must not leave earlier pickings issued while the action
        # reports an error.
        ready = []
        for picking in self:
            if picking.state != "done":
                raise exceptions.UserError(
                    self.env._(
                        "Only validated deliveries can issue a legal "
                        "document; %(picking)s is %(state)s.",
                        picking=picking.display_name,
                        state=picking.state,
                    )
                )
            if not picking.l10n_pt_doc_enabled:
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider is not available for %(picking)s.",
                        picking=picking.display_name,
                    )
                )
            picking._l10n_pt_check_issue_ready()
            provider = picking._l10n_pt_provider()
            if provider is None:
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider %(code)s is not installed.",
                        code=picking.l10n_pt_doc_provider_id.code,
                    )
                )
            provider._check_document_before_issue(picking)
            ready.append(picking)
        for picking in ready:
            picking.l10n_pt_create_document()
            picking._l10n_pt_sync_document_pdf()
            picking._l10n_pt_notify_document_issued()

    def action_l10n_pt_cancel_documents(self):
        """Void the issued legal documents without touching the picking.

        A validated delivery can never be cancelled in stock, so its
        fiscal documents need a void path of their own: each provider
        annuls the remote documents and mirrors the registry rows to
        ``cancel``. Providers are all resolved upfront so a missing
        adapter cannot leave earlier documents voided while a later
        one blocks the batch.
        """
        providers = []
        for picking in self.filtered("l10n_pt_doc_id"):
            provider = picking._l10n_pt_provider()
            if provider is None:
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider %(code)s for "
                        "%(picking)s is not installed. Reinstall it to "
                        "cancel the document.",
                        code=picking.l10n_pt_doc_provider_id.code or "?",
                        picking=picking.display_name,
                    )
                )
            providers.append((picking, provider))
        for picking, provider in providers:
            provider._cancel_fiscal_document(picking)
            picking._l10n_pt_store_cancel_audit()
            picking._l10n_pt_refresh_fiscal_document_pdf()

    def action_l10n_pt_print(self):
        """Print the delivery, serving the certified provider PDF when stored.

        Issued pickings print the provider PDF kept on the fiscal
        document registry row, fetching it on demand when issuance
        could not store it; when the fetch fails the report falls back
        to the native render marked uncertified — the same contract as
        ``account.move.action_print_pdf``. Validated pickings without a
        document follow the provider's guide policy: manual mode blocks
        the print and On Print issues best-effort. Pickings not yet
        validated always print the uncertified slip — no fiscal
        document could represent them yet.
        """
        for picking in self.filtered(
            lambda p: (
                p.state == "done" and p.l10n_pt_doc_enabled and not p.l10n_pt_doc_id
            )
        ):
            provider = picking._l10n_pt_provider()
            policy = provider.guide_policy if provider is not None else "automatic"
            if policy == "manual":
                raise exceptions.UserError(
                    self.env._(
                        "%(picking)s has no issued legal document. Use the "
                        "Issue Legal Document action before printing.",
                        picking=picking.display_name,
                    )
                )
            if policy == "on_print":
                try:
                    with self.env.cr.savepoint():
                        picking.l10n_pt_create_document()
                        picking._l10n_pt_sync_document_pdf()
                        picking._l10n_pt_notify_document_issued()
                except Exception as error:  # noqa: BLE001 - best-effort issuance
                    _logger.info(
                        "Print-time guide issuance failed for %s: %s",
                        picking.display_name,
                        error,
                    )
        for picking in self.filtered("l10n_pt_doc_id"):
            try:
                with self.env.cr.savepoint():
                    picking._l10n_pt_ensure_document_pdf()
            except exceptions.UserError:
                _logger.info(
                    "Provider PDF unavailable for %s; printing uncertified copy",
                    picking.display_name,
                )
        return self.env.ref("stock.action_report_delivery").report_action(self)

    def action_cancel(self):
        # A validated picking cannot be cancelled at all; refuse before
        # any remote annulment so the provider side never diverges from
        # the rolled-back local state. Its documents are voided through
        # action_l10n_pt_cancel_documents instead.
        if self.filtered(
            lambda picking: picking.state == "done" and picking.l10n_pt_doc_id
        ):
            raise exceptions.UserError(
                self.env._(
                    "Validated deliveries cannot be cancelled; cancel "
                    "the legal document from the Portugal Fiscal page "
                    "instead."
                )
            )
        # Void the remote legal document before cancelling locally; a
        # cancelled picking can never be reconfirmed, so the provider
        # call must succeed first or nothing changes. Providers are
        # all resolved upfront so a missing adapter cannot leave
        # earlier documents voided while a later one blocks the batch.
        providers = []
        for picking in self.filtered("l10n_pt_doc_id"):
            provider = picking._l10n_pt_provider()
            if provider is None:
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider %(code)s for "
                        "%(picking)s is not installed. Reinstall it to "
                        "cancel the document.",
                        code=picking.l10n_pt_doc_provider_id.code or "?",
                        picking=picking.display_name,
                    )
                )
            providers.append((picking, provider))
        for picking, provider in providers:
            provider._cancel_fiscal_document(picking)
            picking._l10n_pt_store_cancel_audit()
        res = super().action_cancel()
        for picking, _provider in providers:
            picking._l10n_pt_refresh_fiscal_document_pdf()
        return res

    # Sources with fiscal documents are part of the audit trail and
    # cannot be deleted; refusing here is the point of the override.
    # pylint: disable=no-raise-unlink
    def unlink(self):
        if self.env["l10n_pt.fiscal.document"]._documents_for_refs(
            [f"{picking._name},{picking.id}" for picking in self]
        ):
            raise exceptions.UserError(
                self.env._("Pickings with a fiscal document cannot be deleted.")
            )
        return super().unlink()

    def _l10n_pt_notify_document_issued(self):
        """Log the issued legal document on the picking's chatter."""
        self.ensure_one()
        provider = self._l10n_pt_provider()
        number = self.l10n_pt_doc_number or self.l10n_pt_doc_id
        if not number and self.l10n_pt_doc_type:
            number = self.l10n_pt_doc_type
        document = self.env["l10n_pt.fiscal.document"]._documents_for_refs(
            [f"{self._name},{self.id}"], remote_id=str(self.l10n_pt_doc_id)
        )[:1]
        self.message_post(
            body=self.env._(
                "Legal document %(number)s issued through %(provider)s.",
                number=number or "?",
                provider=provider.name if provider else "?",
            ),
            attachment_ids=document.pdf_attachment_id.ids,
            subtype_xmlid="mail.mt_note",
        )

    def _l10n_pt_ensure_document_pdf(self):
        self.ensure_one()
        # Serve the newest still-valid document: the picking's
        # l10n_pt_doc_id pointer may reference a row annulled through
        # the registry, whose PDF must never be printed as the legal
        # copy. With no done document left there is nothing to fetch —
        # the report falls back to the native slip.
        document = self._l10n_pt_latest_fiscal_document()
        if not document or not document.remote_id:
            return
        if attachment := document.pdf_attachment_id:
            self._l10n_pt_set_main_attachment(attachment)
            return attachment
        content = self._l10n_pt_fetch_document_pdf(remote_id=document.remote_id)
        attachment = self._l10n_pt_create_pdf_attachment(
            "%s.pdf" % (document.name or self.l10n_pt_doc_number or self.display_name),
            content,
        )
        document.pdf_attachment_id = attachment
        self._l10n_pt_set_main_attachment(attachment)
        return attachment

    def _l10n_pt_sync_document_pdf(self):
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                provider = self._l10n_pt_provider()
                if provider is None or not self.l10n_pt_doc_id:
                    return
                content = None
                for attempt in range(4):
                    try:
                        content = provider._get_fiscal_document_pdf(self)
                        break
                    except exceptions.UserError:
                        # A still-rendering PDF surfaces as a user error
                        # (InvoiceXpress answers 202 until ready); retry
                        # briefly so the issuance note can carry the
                        # attachment instead of almost always missing it.
                        if attempt == 3:
                            break
                        time.sleep(_PDF_RETRY_DELAY)
                if not (isinstance(content, bytes) and content.startswith(b"%PDF-")):
                    return
                document = self.env["l10n_pt.fiscal.document"]._documents_for_refs(
                    [f"{self._name},{self.id}"],
                    remote_id=str(self.l10n_pt_doc_id),
                )[:1]
                if not document:
                    return
                attachment = self._l10n_pt_create_pdf_attachment(
                    "%s.pdf" % (document.name or self.display_name), content
                )
                document.pdf_attachment_id = attachment
                self._l10n_pt_set_main_attachment(attachment)
        except Exception as error:  # noqa: BLE001 - best-effort sync
            # Issuance succeeded; a later fetch can retry the PDF.
            _logger.info(
                "Provider PDF unavailable for %s: %s", self.display_name, error
            )
