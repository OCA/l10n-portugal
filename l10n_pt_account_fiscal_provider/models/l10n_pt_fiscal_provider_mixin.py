# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import logging
import time

from odoo import api, exceptions, fields, models

_logger = logging.getLogger(__name__)

# The provider renders PDFs asynchronously and answers "pending" right
# after issuance. Tests zero it through the ``l10n_pt_pdf_retry_delay``
# context key instead of patching.
_PDF_RETRY_DELAY = 2
_PDF_RETRY_ATTEMPTS = 4


class L10nPtFiscalProviderMixin(models.AbstractModel):
    """Fields and actions for models backed by a legal document provider."""

    _name = "l10n_pt.fiscal.provider.mixin"
    _description = "Legal Document Mixin"

    l10n_pt_doc_provider_id = fields.Many2one(
        "l10n_pt.fiscal.provider",
        string="Legal Document Provider",
        ondelete="restrict",
        compute="_compute_l10n_pt_doc_provider_id",
        store=True,
        readonly=False,
        copy=False,
    )
    l10n_pt_doc_type = fields.Selection(
        selection="_selection_l10n_pt_doc_type",
        string="Document Type",
        compute="_compute_l10n_pt_doc_type",
        store=True,
        readonly=False,
        copy=False,
    )
    l10n_pt_doc_id = fields.Char(string="Legal Document ID", copy=False, readonly=True)
    l10n_pt_doc_number = fields.Char(
        string="Legal Document Number", copy=False, readonly=True
    )
    l10n_pt_doc_cancel_reason = fields.Char(
        string="Cancellation Reason", copy=False, readonly=True
    )
    l10n_pt_doc_cancelled_by = fields.Many2one(
        "res.users", string="Cancelled By", copy=False, readonly=True
    )
    l10n_pt_doc_cancelled_date = fields.Datetime(
        string="Cancellation Date", copy=False, readonly=True
    )
    l10n_pt_doc_enabled = fields.Boolean(compute="_compute_l10n_pt_doc_enabled")
    l10n_pt_doc_series_id = fields.Many2one(
        "l10n_pt.fiscal.series",
        string="Document Series",
        copy=False,
        ondelete="restrict",
        check_company=True,
        help="Fiscal series the document is issued on. Empty uses the "
        "provider default resolution.",
    )
    l10n_pt_doc_series_enabled = fields.Boolean(
        compute="_compute_l10n_pt_doc_series_enabled"
    )
    l10n_pt_fiscal_document_count = fields.Integer(
        compute="_compute_l10n_pt_fiscal_document_count"
    )
    l10n_pt_pdf_uncertified = fields.Boolean(
        compute="_compute_l10n_pt_pdf_uncertified",
        help="Reports for this record render an uncertified copy: a "
        "fiscal document exists but its certified PDF was never stored.",
    )

    def _compute_l10n_pt_doc_provider_id(self):
        # Set the provider record; extending models override this
        self.l10n_pt_doc_provider_id = False

    @api.model
    def _selection_l10n_pt_doc_type(self):
        """The fiscal document registry owns the canonical AT document
        type vocabulary."""
        return self.env["l10n_pt.fiscal.document"]._selection_l10n_pt_doc_type()

    @api.depends("l10n_pt_doc_provider_id")
    def _compute_l10n_pt_doc_type(self):
        for doc in self:
            provider = doc._l10n_pt_provider()
            doc.l10n_pt_doc_type = provider is not None and provider._get_document_type(
                doc
            )

    @api.depends("l10n_pt_doc_provider_id")
    def _compute_l10n_pt_doc_enabled(self):
        # Base floor: a provider is selected. Extending models restrict
        # this further — e.g. account.move requires the journal's
        # provider to also be configured (journal.l10n_pt_doc_enabled).
        for doc in self:
            provider = doc.l10n_pt_doc_provider_id
            doc.l10n_pt_doc_enabled = bool(provider and provider.active)

    @api.depends("l10n_pt_doc_enabled", "l10n_pt_doc_provider_id", "l10n_pt_doc_type")
    def _compute_l10n_pt_doc_series_enabled(self):
        for doc in self:
            provider = doc._l10n_pt_provider()
            doc.l10n_pt_doc_series_enabled = bool(
                doc.l10n_pt_doc_enabled
                and provider is not None
                and provider._supports_document_series(doc)
            )

    @api.depends()
    def _compute_l10n_pt_fiscal_document_count(self):
        doc_refs = {doc.id: doc._l10n_pt_fiscal_document_refs() for doc in self}
        all_refs = list({ref for refs in doc_refs.values() for ref in refs})
        groups = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .read_group(
                [
                    ("related_ref", "in", all_refs),
                    ("state", "in", ("done", "cancel")),
                ],
                ["related_ref"],
                ["__count"],
            )
            if all_refs
            else []
        )
        counts = {related_ref: count for related_ref, count in groups}
        for doc in self:
            doc.l10n_pt_fiscal_document_count = sum(
                counts.get(ref, 0) for ref in doc_refs[doc.id]
            )

    def _l10n_pt_provider(self):
        self.ensure_one()
        provider = self.l10n_pt_doc_provider_id
        if provider and provider.code in provider._provider_codes():
            return provider

    def _l10n_pt_has_provider(self):
        """Whether the record is backed by a fiscal document provider.

        True when a provider is configured on the record or a document was
        already issued (``l10n_pt_doc_id``) — the latter keeps working even
        if the provider was later uninstalled or the field cleared.
        """
        self.ensure_one()
        return bool(self.l10n_pt_doc_provider_id or self.l10n_pt_doc_id)

    def l10n_pt_create_document(self):
        for doc in self.filtered("l10n_pt_doc_enabled"):
            if not doc.l10n_pt_doc_type:
                raise exceptions.UserError(
                    self.env._(
                        "Document %(doc)s is missing the legal document type!",
                        doc=doc.display_name,
                    )
                )
            provider = doc._l10n_pt_provider()
            if provider is None:
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider %(code)s is not installed.",
                        code=doc.l10n_pt_doc_provider_id.code,
                    )
                )
            provider._create_fiscal_document(doc)

    def _l10n_pt_store_document(
        self, remote_id, number, *, extra=None, additional=False
    ):
        """Store the issued document identity; the only sanctioned write path.

        Providers call this once the provider API has created the legal
        document. ``extra`` carries provider-specific fields (environment,
        series scope, ...) written in the same transaction. The provider
        document link lives on the fiscal document registry row
        (``preview_url``), not on the source record.

        ``additional`` is for sources that can carry several legal
        documents (e.g. several transport guias per delivery): the
        pointer then moves to the newest document instead of refusing
        the relink.
        """
        self.ensure_one()
        self.check_access("write")
        if not remote_id or number is None or not str(number).strip():
            raise exceptions.UserError(
                self.env._(
                    "The legal document on %(doc)s is missing its "
                    "identifier or number.",
                    doc=self.display_name,
                )
            )
        number = str(number).strip()
        if self.l10n_pt_doc_id and not additional:
            raise exceptions.UserError(
                self.env._(
                    "%(doc)s already carries legal document "
                    "%(number)s; it cannot be relinked.",
                    doc=self.display_name,
                    number=self.l10n_pt_doc_number or self.l10n_pt_doc_id,
                )
            )
        self.write(
            {
                "l10n_pt_doc_id": remote_id,
                "l10n_pt_doc_number": number,
                **(extra or {}),
            }
        )

    def _l10n_pt_store_cancel_audit(self):
        """Record who voided the legal document and why.

        Called once the provider confirmed the remote annulment; the
        reason travels in the context as ``l10n_pt_doc_cancel_reason``
        when the cancel wizard collected it.
        """
        self.ensure_one()
        self.write(
            {
                "l10n_pt_doc_cancel_reason": self.env.context.get(
                    "l10n_pt_doc_cancel_reason"
                )
                or False,
                "l10n_pt_doc_cancelled_by": self.env.user.id,
                "l10n_pt_doc_cancelled_date": fields.Datetime.now(),
            }
        )

    def _l10n_pt_check_document_issued(self):
        """Raise when no legal document was issued for this record yet."""
        self.ensure_one()
        if not self.l10n_pt_doc_id:
            raise exceptions.UserError(
                self.env._(
                    "The legal document has not been issued. "
                    "Issue it before printing or sending it."
                )
            )

    def _l10n_pt_poll_document_pdf(self):
        """Bounded best-effort fetch of the provider PDF after issuance.

        Providers render PDFs asynchronously, so the first attempts may
        fail or answer pending; retry briefly while no attachment
        results. Reaching this method means issuance just succeeded
        against a healthy provider, so fetch failures are almost always
        the pending render. Any failure is contained: it never rolls
        back the business operation that issued the document.
        """
        self.ensure_one()
        attachment = None
        delay = self.env.context.get("l10n_pt_pdf_retry_delay", _PDF_RETRY_DELAY)
        for attempt in range(_PDF_RETRY_ATTEMPTS):
            if attempt:
                time.sleep(delay)
            try:
                with self.env.cr.savepoint():
                    attachment = self._l10n_pt_ensure_document_pdf()
            except Exception as error:  # noqa: BLE001 - best-effort sync
                _logger.info(
                    "Provider PDF unavailable for %s: %s", self.display_name, error
                )
                continue
            if attachment:
                break
        return attachment

    def _l10n_pt_fetch_document_pdf(self, remote_id=None):
        """Download the document's provider PDF bytes.

        Provider resolution failures surface as a clean not-installed
        error, provider UserErrors (e.g. the PDF still generating)
        propagate unchanged, and unexpected exceptions or non-PDF
        payloads surface as the retryable unavailable error — never a
        500. ``remote_id`` overrides the document pointer for sources
        carrying several legal documents.
        """
        self.ensure_one()
        # Issued-document operations resolve the issuer from the
        # registry first: live config may have moved to another
        # provider since the document was issued.
        provider = (
            self._l10n_pt_registry_provider(remote_id=remote_id)
            or self._l10n_pt_provider()
        )
        if provider is None:
            code = self.l10n_pt_doc_provider_id.code or self._l10n_pt_registry_code(
                remote_id=remote_id
            )
            raise exceptions.UserError(
                self.env._(
                    "The legal document provider %(code)s is not installed. "
                    "Reinstall it to retrieve the PDF.",
                    code=code or "?",
                )
            )
        try:
            content = provider._get_fiscal_document_pdf(self, remote_id=remote_id)
        except exceptions.UserError:
            raise
        except Exception:
            # Provider bugs or unexpected payloads must surface as a
            # clean "unavailable" error, not a 500.
            _logger.exception(
                "Legal document PDF fetch failed for %s", self.display_name
            )
            content = None
        if not isinstance(content, bytes) or not content.startswith(b"%PDF-"):
            raise exceptions.UserError(
                self.env._("The legal document PDF is unavailable. Try again later.")
            )
        return content

    def _l10n_pt_create_pdf_attachment(self, name, content, res_field=False):
        """Store provider PDF bytes as an attachment on this record."""
        self.ensure_one()
        return self.env["ir.attachment"].create(
            {
                "name": name,
                "res_model": self._name,
                "res_id": self.id,
                "res_field": res_field,
                "mimetype": "application/pdf",
                "raw": content,
            }
        )

    def _l10n_pt_set_main_attachment(self, attachment):
        """Pin the certified PDF as the record's main attachment.

        Field-backed attachments (``res_field`` set) are hidden from
        plain attachment searches, so the chatter preview only shows
        the PDF when it is explicitly registered as the main one;
        otherwise it stays invisible until the web client happens to
        auto-heal it on some later form load.
        """
        if (
            hasattr(self, "_message_set_main_attachment_id")
            and self.message_main_attachment_id != attachment
        ):
            self._message_set_main_attachment_id(attachment, force=True)

    def _l10n_pt_refresh_fiscal_document_pdf(self):
        """Re-download the provider PDF after a remote state change.

        Annulment makes the provider regenerate the document (e.g.
        FaturaCerto marks it as cancelled); the annulled copy is stored
        as a new attachment so the issued-version PDF stays untouched
        and prints and the registry never serve the pre-annulment
        version. Best-effort: a fetch failure only logs — the remote
        transition already succeeded — except provider UserErrors
        (e.g. the annulled PDF still generating), which warn the user
        without rolling back the cancel.
        """
        self.ensure_one()
        if not self.l10n_pt_doc_id:
            return
        try:
            with self.env.cr.savepoint():
                provider = (
                    self._l10n_pt_registry_provider(remote_id=self.l10n_pt_doc_id)
                    or self._l10n_pt_provider()
                )
                if provider is None:
                    return
                if not provider._fetch_pdf_on_cancel(self):
                    return
                document = self.env["l10n_pt.fiscal.document"]._documents_for_refs(
                    [f"{self._name},{self.id}"],
                    remote_id=str(self.l10n_pt_doc_id),
                )[:1]
                if not document:
                    return
                content = provider._get_fiscal_document_pdf(self)
                if not (isinstance(content, bytes) and content.startswith(b"%PDF-")):
                    return
                # The annulled PDF is stored as a new plain attachment —
                # never overwriting the issued-version copy — because
                # field-backed files (res_field set, e.g.
                # invoice_pdf_report_file) are hidden from attachment
                # searches and would leave the chatter preview showing
                # the pre-annulment copy.
                attachment = self._l10n_pt_create_pdf_attachment(
                    "%s.pdf" % (document.name or self.display_name), content
                )
                document.pdf_attachment_id = attachment
                # The form preview shows the record's main attachment;
                # point it at the annulled copy.
                self._l10n_pt_set_main_attachment(attachment)
        except exceptions.UserError as error:
            # The annulment already succeeded remotely and locally;
            # raising here would roll the cancel back. Warn the user
            # instead — the annulled PDF is still generating and is
            # fetched on demand by Print/Download.
            self.env.user.partner_id._bus_send(
                "account_notification",
                {
                    "type": "warning",
                    "title": self.env._("Legal document PDF pending"),
                    "message": str(error),
                    "action_button": {
                        "name": self.env._("Open"),
                        "action_name": self.display_name,
                        "model": self._name,
                        "res_ids": self.ids,
                    },
                },
            )
        except Exception as error:  # noqa: BLE001 - best-effort refresh
            _logger.info(
                "Provider PDF refresh failed for %s: %s",
                self.display_name,
                error,
            )

    def _l10n_pt_fiscal_document_refs(self):
        """``related_ref`` values the Fiscal Documents button lists.

        Defaults to the record itself; documents that aggregate related
        sources (e.g. receipts issued by payments settling an invoice)
        extend this. Guards and PDF selection keep using the strict
        ``_l10n_pt_fiscal_documents`` instead.
        """
        return [f"{doc._name},{doc.id}" for doc in self]

    def action_view_l10n_pt_fiscal_documents(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Fiscal Documents"),
            "res_model": "l10n_pt.fiscal.document",
            "view_mode": "list,form",
            "domain": [
                ("related_ref", "in", self._l10n_pt_fiscal_document_refs()),
                ("state", "in", ("done", "cancel")),
            ],
            "context": {"create": False},
        }

    def _l10n_pt_fiscal_documents(self):
        """Fiscal document registry rows issued from this record."""
        return self.env["l10n_pt.fiscal.document"]._documents_for_refs(
            [f"{doc._name},{doc.id}" for doc in self], state="done"
        )

    def _l10n_pt_latest_fiscal_document(self):
        """Most recently issued done fiscal document for this record."""
        self.ensure_one()
        return self._l10n_pt_fiscal_documents().sorted("id")[-1:]

    def _l10n_pt_registry_provider(self, remote_id=None):
        """Provider that issued this record's legal documents.

        Live provider resolution follows the fiscal journal
        configuration, which a payment loses when its cancel
        unreconciles the settled invoices first; the registry rows
        keep the provider code that actually issued each document and
        remain the source of truth for voiding and PDF retrieval.
        ``remote_id`` scopes the lookup to one document; any lifecycle
        state counts — an already-annulled row still proves which
        provider issued the document.
        """
        self.ensure_one()
        Provider = self.env["l10n_pt.fiscal.provider"]
        documents = self.env["l10n_pt.fiscal.document"]._documents_for_refs(
            [f"{self._name},{self.id}"],
            remote_id=str(remote_id) if remote_id else None,
        )
        for code in dict.fromkeys(documents.mapped("provider")):
            provider = Provider._get_provider(code)
            if provider and provider.code in provider._provider_codes():
                return provider
        return None

    def _l10n_pt_registry_code(self, remote_id=None):
        """Provider code recorded on this record's registry rows.

        Unlike ``_l10n_pt_registry_provider`` this does not check
        whether the adapter is still installed — used for error
        messages that must name the issuer even when it is gone.
        """
        self.ensure_one()
        document = self.env["l10n_pt.fiscal.document"]._documents_for_refs(
            [f"{self._name},{self.id}"],
            remote_id=str(remote_id) if remote_id else None,
        )[:1]
        return document.provider or False

    def _l10n_pt_report_pdf_attachment(self):
        """Certified PDF to serve instead of a QWeb render, if stored.

        Returns ``None`` when no certified PDF is available; the
        record's reports then render with ``l10n_pt_pdf_uncertified``
        set so templates can mark the copy as uncertified.
        """
        self.ensure_one()
        document = self._l10n_pt_latest_fiscal_document()
        if document and document.pdf_attachment_id:
            return document.pdf_attachment_id
        return None

    @api.depends()
    def _compute_l10n_pt_pdf_uncertified(self):
        for doc in self:
            document = doc._l10n_pt_latest_fiscal_document()
            doc.l10n_pt_pdf_uncertified = bool(
                document and not document.pdf_attachment_id
            )

    def _l10n_pt_fiscal_journal(self):
        """Journal holding this document's fiscal configuration.

        Defaults to the record's own ``journal_id``; documents whose
        fiscal setup lives on another journal (e.g. payments inheriting
        the settled invoice's journal) override this.
        """
        self.ensure_one()
        if "journal_id" in self._fields:
            return self.journal_id
        return self.env["account.journal"]

    def _l10n_pt_doc_series_for(self, doc_type):
        """Local series configured for ``doc_type``, if any.

        A series picked on the document wins over the journal pin; a
        stale pick from another provider never applies. Returns an
        empty recordset when nothing is configured so providers can
        fall back to their own resolution.
        """
        self.ensure_one()
        series = self.l10n_pt_doc_series_id
        if series and series.provider_id != self.l10n_pt_doc_provider_id:
            series = self.env["l10n_pt.fiscal.series"]
        if series:
            return series
        # Series pins resolve on the fiscal configuration record: a
        # payment settling an invoice uses the invoice journal's
        # receipt pin (receipts follow the invoice's series family); a
        # standalone payment falls back to its own bank journal's pin.
        # Documents configured elsewhere (e.g. a picking's operation
        # type) override _l10n_pt_fiscal_series_source.
        source = self._l10n_pt_fiscal_series_source()
        if source:
            return source._l10n_pt_doc_series(doc_type)
        return self.env["l10n_pt.fiscal.series"]

    def _l10n_pt_fiscal_series_source(self):
        """Record holding this document's series pin.

        Defaults to the fiscal journal; documents whose fiscal
        configuration lives on another record (e.g. the operation
        type of a stock picking) override this.
        """
        return self._l10n_pt_fiscal_journal()

    def _l10n_pt_credit_reason(self):
        """Rectificativo reason carried by the document's reference.

        The reversal and debit-note wizards embed the reason in ``ref``
        as "<prefix><original name>, <reason>"; strip that prefix when
        the linked original identifies it. Wizard runs without a
        reason leave a reference that ends at the original name
        ("Reversal of: FT/1", or the bare name on debit notes); those
        count as no reason so the issuer can demand one. Manually
        written references are used as-is.
        """
        self.ensure_one()
        ref = (self.ref or "").strip() if "ref" in self._fields else ""
        original = self.browse()
        for link_field in ("reversed_entry_id", "debit_origin_id"):
            if link_field in self._fields and self[link_field]:
                original = self[link_field]
                break
        if original and original.name:
            marker = f"{original.name}, "
            if marker in ref:
                return ref.split(marker, 1)[1].strip()
            if ref.endswith(original.name):
                return ""
        return ref

    def _l10n_pt_check_credit_document(self):
        """Structural rules a credit document must satisfy before issuance.

        Provider adapters call this from their pre-issue checks: the
        document must reverse a posted customer invoice issued by the
        same provider, for the same company and customer.
        """
        self.ensure_one()
        original = self.reversed_entry_id
        if (
            not original
            or original.move_type != "out_invoice"
            or original.state != "posted"
        ):
            raise exceptions.UserError(
                self.env._(
                    "A credit note must reverse a posted customer invoice; "
                    "%(doc)s has no valid original invoice.",
                    doc=self.display_name,
                )
            )
        if original.l10n_pt_doc_provider_id != self.l10n_pt_doc_provider_id:
            raise exceptions.UserError(
                self.env._(
                    "The original invoice %(invoice)s was not issued "
                    "through the same legal document provider.",
                    invoice=original.display_name,
                )
            )
        if not original.l10n_pt_doc_id:
            raise exceptions.UserError(
                self.env._(
                    "The original invoice %(invoice)s has no issued "
                    "legal document; post and issue it before crediting.",
                    invoice=original.display_name,
                )
            )
        if (
            original.company_id != self.company_id
            or original.commercial_partner_id != self.commercial_partner_id
        ):
            raise exceptions.UserError(
                self.env._(
                    "The credit note %(doc)s must belong to the same "
                    "company and customer as its original invoice.",
                    doc=self.display_name,
                )
            )

    def _l10n_pt_check_debit_document(self):
        """Structural rules a debit document must satisfy before issuance.

        Mirror of ``_l10n_pt_check_credit_document`` for debit notes:
        the document must debit a posted customer invoice issued by the
        same provider, for the same company and customer. Debit notes
        on credit notes are rejected: rectificativos can only
        reference invoices.
        """
        self.ensure_one()
        original = self.debit_origin_id if "debit_origin_id" in self._fields else False
        if (
            not original
            or original.move_type != "out_invoice"
            or original.state != "posted"
        ):
            raise exceptions.UserError(
                self.env._(
                    "A debit note must reference a posted customer "
                    "invoice; %(doc)s has no valid original invoice.",
                    doc=self.display_name,
                )
            )
        if original.l10n_pt_doc_provider_id != self.l10n_pt_doc_provider_id:
            raise exceptions.UserError(
                self.env._(
                    "The original invoice %(invoice)s was not issued "
                    "through the same legal document provider.",
                    invoice=original.display_name,
                )
            )
        if not original.l10n_pt_doc_id:
            raise exceptions.UserError(
                self.env._(
                    "The original invoice %(invoice)s has no issued "
                    "legal document; post and issue it before debiting.",
                    invoice=original.display_name,
                )
            )
        if (
            original.company_id != self.company_id
            or original.commercial_partner_id != self.commercial_partner_id
        ):
            raise exceptions.UserError(
                self.env._(
                    "The debit note %(doc)s must belong to the same "
                    "company and customer as its original invoice.",
                    doc=self.display_name,
                )
            )
