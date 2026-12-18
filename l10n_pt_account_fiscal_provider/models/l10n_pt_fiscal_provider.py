# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from typing import ClassVar

from odoo import api, exceptions, fields, models


class L10nPtFiscalProvider(models.Model):
    """Registry row and contract for legal document providers.

    Provider modules extend this model with ``_inherit`` (no ``_name``),
    declare their code through ``selection_add`` on ``code`` and
    override the contract methods below, each guarded by
    ``self.code`` — the same pattern as ``payment.provider`` and
    ``delivery.carrier``. Uninstalling an adapter archives its
    provider rows through the selection ``ondelete`` policy.
    """

    _name = "l10n_pt.fiscal.provider"
    _description = "Legal Document Provider"
    _order = "name, id"

    name = fields.Char(required=True)
    code = fields.Selection(
        selection=[],
        required=True,
        readonly=True,
        copy=False,
        help="Provider adapter code; each adapter module adds its own "
        "value through ``selection_add``.",
    )
    active = fields.Boolean(default=True)
    # Document generation eagerness, one policy per document family.
    # Each value encodes both the issuance timing and the PDF fetch
    # behavior; see readme/SPECS.md "Issuance and PDF-fetch eagerness".
    invoice_policy = fields.Selection(
        selection=[
            ("automatic", "Automatic"),
            ("manual", "Manual"),
        ],
        string="Invoices PDF",
        default="automatic",
        required=True,
        help="Invoice issuance is always automatic at posting and blocking. "
        "This chooses when the certified PDF is fetched: Automatic polls the "
        "provider right after issuance; Manual fetches on print demand or "
        "through the explicit retry, keeping posting fast.",
    )
    receipt_policy = fields.Selection(
        selection=[
            ("automatic", "Automatic"),
            ("on_print", "On Print"),
            ("manual", "Manual"),
        ],
        string="Receipts",
        default="automatic",
        required=True,
        help="Automatic: issue at payment posting or reconciliation, "
        "blocking on failure, and poll the PDF. On Print: printing the "
        "receipt issues it best-effort. Manual: receipts are only issued "
        "through the explicit action and printing is blocked until then.",
    )
    guide_policy = fields.Selection(
        selection=[
            ("automatic", "Automatic"),
            ("on_print", "On Print"),
            ("manual", "Manual"),
        ],
        string="Guides",
        default="automatic",
        required=True,
        help="Automatic: issue at picking validation, blocking on failure, "
        "and poll the PDF. On Print: printing the delivery slip issues the "
        "guide best-effort. Manual: guides are only issued through the "
        "explicit action and printing is blocked until then.",
    )
    quotation_policy = fields.Selection(
        selection=[
            ("manual", "Manual"),
            ("on_print", "On Print"),
        ],
        string="Quotations",
        default="manual",
        required=True,
        help="Manual: printing or sending requires a current explicitly "
        "issued document. On Print: printing or sending issues the document "
        "best-effort and fetches the PDF in the same go.",
    )
    # Common ``account.move`` ``move_type`` → AT document type mapping
    # shared by adapters; ``_get_document_type`` implementations return
    # the subset they support, or override entirely for other source
    # models or vocabularies.
    _account_move_doc_types: ClassVar[dict] = {
        "out_invoice": "FT",
        "out_refund": "NC",
    }
    _unique_code = models.Constraint(
        "UNIQUE(code)", "A legal document provider code must be unique."
    )

    @api.model
    def _provider_codes(self):
        """Return the codes declared by the installed provider adapters."""
        return self._fields["code"].get_values(self.env)

    @api.model
    def _register_provider(self, code):
        """Get-or-create the durable registry row for an installed adapter.

        Called from each adapter's ``post_init_hook`` so the provider is
        selectable as soon as the module is installed. An existing row —
        e.g. archived by an administrator or left over from a previous
        install — is revived rather than duplicated; the row must persist
        across uninstall because issued documents reference it.
        """
        if code not in self._provider_codes():
            raise exceptions.UserError(
                self.env._(
                    "The legal document provider %(code)s is not installed.",
                    code=code,
                )
            )
        if record := self._get_provider(code):
            record.active = True
            return record
        label = dict(self._fields["code"].selection).get(code, code)
        return (
            self.sudo()
            .with_context(active_test=False)
            .create({"code": code, "name": label})
        )

    @api.model
    def _get_provider(self, code):
        """Return the registry row for ``code``, archived rows included."""
        return (
            self.sudo()
            .with_context(active_test=False)
            .search([("code", "=", code)], limit=1)
        )

    # -- Provider hooks -----------------------------------------------------
    # Adapters override these hooks on records whose ``code`` they own.
    # Every override must start with ``if self.code != "<code>": return
    # super().<hook>(...)`` so records of other providers keep the
    # defaults below.
    #
    # ``document`` is the Odoo source record the legal document is issued
    # for — ``account.move`` for invoices and credit notes,
    # ``account.payment`` for receipts, and whatever source model future
    # bridges add. Adapters read it to build the provider payload and
    # store the issued identity through the document's
    # ``_l10n_pt_store_document``.
    # ``journal`` is the fiscal journal providing the provider
    # configuration (the invoice journal for payments settling sales
    # documents, the payment's own journal otherwise).

    def _is_available(self, journal):
        """Return True when the provider is configured and usable for
        this journal — e.g. company credentials set, plus any
        journal-scoped configuration the provider needs."""
        return False

    def _get_document_type(self, document):
        """Return the document type code to use for this document.

        Codes must be AT document type codes (``FT``, ``NC``, ...),
        the same vocabulary as ``l10n_pt.fiscal.series.doc_type``:
        the document series picker matches the stored document type
        against that selection, so other vocabularies only get global
        (untyped) series.
        """
        return False

    def _auto_create_payment_receipts(self, journal):
        """Whether payment receipts are automatically issued for a journal.

        Automatic issuance happens when payments are posted or reconciled.
        Providers returning ``False`` keep payments and explicit issuance
        untouched.
        """
        return True

    def _create_fiscal_document(self, document):
        """Create and finalize the legal document on the provider.

        Implementations must be idempotent: posting a batch issues documents
        one by one inside a single transaction, so a failure on a later
        document rolls back the local writes of earlier ones while their
        remote documents stay issued. A repost must return the existing
        remote document (e.g. via an idempotency key) instead of creating a
        duplicate.

        Implementations write ``l10n_pt_doc_id`` and ``l10n_pt_doc_number``
        on the document through ``_l10n_pt_store_document``; the provider
        document link goes to ``preview_url`` on the fiscal document
        registry row at registration.
        """
        raise exceptions.UserError(
            self.env._(
                "The %(provider)s provider does not support issuing legal documents.",
                provider=self.name,
            )
        )

    def _cancel_fiscal_document(self, document):
        """Void the legal document on the provider ("anular").

        Optional — providers that cannot void documents keep the default,
        which refuses the cancellation so the remote document is never
        orphaned by a local cancel. Cancelled documents cannot be
        reconfirmed; corrections go through credit notes.

        Implementations must be idempotent: a batch cancel calls this once
        per document and a retry after a mid-batch provider failure must
        not fail on documents already voided.

        The user-provided annulment reason, when collected by the cancel
        wizard, is available in the context as
        ``l10n_pt_doc_cancel_reason``.
        """
        raise exceptions.UserError(
            self.env._(
                "The %(provider)s provider does not support cancelling "
                "legal documents.",
                provider=self.name,
            )
        )

    def _cancel_fiscal_document_record(self, document):
        """Mirror a remote annulment on the fiscal registry row."""
        self.env["l10n_pt.fiscal.document"]._documents_for_refs(
            [f"{document._name},{document.id}"],
            remote_id=str(document.l10n_pt_doc_id),
        ).action_cancel()

    def _l10n_pt_cancel_reason(self):
        """Annulment reason from the context, with a generic fallback.

        The cancel wizards and the fiscal document form collect the
        reason and pass it as ``l10n_pt_doc_cancel_reason``; providers
        require a non-empty message on the remote transition.
        """
        return (
            self.env.context.get("l10n_pt_doc_cancel_reason") or "Anulado no Odoo"
        ).strip()

    def _cancel_fiscal_document_row(self, fiscal_document):
        """Void a single fiscal registry row on the provider ("anular").

        Optional — finer-grained than ``_cancel_fiscal_document``, which
        voids every document of a source record. Sources issuing several
        documents (pickings with multiple transport documents, payments
        settling several invoices) implement this so each registry row
        can be annulled on its own. Implementations annul only
        ``fiscal_document``'s remote document and mirror the row to
        ``cancel``.
        """
        raise exceptions.UserError(
            self.env._(
                "The %(provider)s provider does not support cancelling "
                "individual legal documents.",
                provider=self.name,
            )
        )

    def _get_fiscal_document_pdf(self, document, remote_id=None):
        """Return the legal document's PDF bytes, or None if unavailable.

        Optional — providers without a PDF endpoint leave it out;
        no reference document is then stored on the record.
        ``remote_id`` overrides the document pointer: sources carrying
        several legal documents (multi-receipt payments) fetch each one
        by its own provider identifier.
        """
        return

    def _get_draft_document_pdf(self, document):
        """Return PDF bytes previewing the draft document, or None.

        Optional — providers with server-side draft support override
        this to create/update the remote draft and render its preview.
        Bytes are served as the print result; None falls back to the
        native draft render, and UserErrors (e.g. the preview is still
        generating) propagate so the user retries instead of getting
        the wrong render.
        """
        return

    def _fetch_pdf_on_cancel(self, document):
        """Return True to re-download the annulled document's PDF right
        after cancelling; False defers retrieval to the Print action.
        Providers that regenerate the annulled PDF asynchronously only
        fail the immediate attempt, so they opt out."""
        return True

    def _check_document_before_issue(self, document):
        """Validate ``document`` while it is still a draft, before posting.

        Called from ``account.move._post`` for provider-enabled documents
        that are due, so configuration and payload problems surface before
        the remote call inside ``_create_fiscal_document``. The check runs
        again at issuance; both paths must enforce the same rules. Default
        no-op — providers override with the usual ``self.code`` guard.
        """

    def _supports_document_series(self, document):
        """Return True when the provider can issue ``document`` on a
        user-chosen fiscal series.

        Default False: providers without per-document series
        selection keep their own defaults and the picker stays hidden.
        Called from a computed field on every form load:
        implementations must be cheap and must not call provider APIs.
        """
        return False

    def _sync_document_series(self):
        """Mirror the provider's fiscal series into
        ``l10n_pt.fiscal.series`` for the current company.

        Optional: providers without a series API keep the default
        no-op. Implementations upsert records keyed on
        ``(provider record, company, remote_code)`` and return the
        number of records written for user feedback.
        """
        return 0
