# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, exceptions, models
from odoo.api import ormcache


class L10nPtInvoiceProvider(models.AbstractModel):
    """Contract for legal document providers (InvoiceXpress, core AT, ...).

    Provider modules create a model inheriting this contract and set
    ``_provider_code``. Documents use the provider through this API only;
    endpoints and payloads stay in the provider module.
    """

    _name = "l10n_pt.invoice.provider"
    _description = "Legal Document Provider"

    _provider_code = None

    @api.model
    @ormcache()
    def _provider_model_names(self):
        """Return ``{code: model_name}`` for all registered providers."""
        return {
            code: model_name
            for model_name in self.env.registry
            if (code := getattr(self.env[model_name], "_provider_code", None))
        }

    @api.model
    def _provider_codes(self):
        """Return the codes of all registered providers."""
        return list(self._provider_model_names())

    @api.model
    def _get_provider(self, code):
        """Return the provider model registered for the given code."""
        if model_name := self._provider_model_names().get(code):
            return self.env[model_name]

    def is_available(self, journal):
        """Return True when the provider is configured and usable
        for this journal — e.g. company credentials set, plus any
        journal-scoped configuration the provider needs."""
        raise NotImplementedError

    def get_document_type(self, document):
        """Return the document type code to use for this document."""
        raise NotImplementedError

    def create_document(self, document):
        """Create and finalize the legal document on the provider.

        Implementations must be idempotent: posting a batch issues documents
        one by one inside a single transaction, so a failure on a later
        document rolls back the local writes of earlier ones while their
        remote documents stay issued. A repost must return the existing
        remote document (e.g. via an idempotency key) instead of creating a
        duplicate.

        Implementations write ``l10n_pt_doc_id``, ``l10n_pt_doc_permalink``
        and ``l10n_pt_doc_number`` on the document.
        """
        raise NotImplementedError

    def settle_document(self, document):
        """Mark the provider document as paid/settled.

        Optional — providers that don't track payment state (or settle via
        separate documents) may leave this out. The call is deferred to
        after commit and implementations must be idempotent: payment-state
        recomputes can replay it for the same document.
        """
        return

    def cancel_document(self, document):
        """Void the legal document on the provider ("anular").

        Optional — providers that cannot void documents keep the default,
        which refuses the cancellation so the remote document is never
        orphaned by a local cancel. Cancelled documents cannot be
        reconfirmed; corrections go through credit notes.

        Implementations must be idempotent: a batch cancel calls this once
        per document and a retry after a mid-batch provider failure must
        not fail on documents already voided.
        """
        raise exceptions.UserError(
            self.env._(
                "The %(provider)s provider does not support cancelling "
                "legal documents.",
                provider=self._description,
            )
        )

    def get_document_pdf(self, document):
        """Return the legal document's PDF bytes, or None if unavailable.

        Optional — providers without a PDF endpoint leave it out;
        no reference document is then stored on the record.
        """
        return

    def can_email_document(self, journal):
        """Return True when the provider supports email sending
        and is configured for it on this journal's company.

        Default False — providers that send email override this.
        """
        return False

    def email_document(self, document, ignore_no_config=False):
        """Send the document by email through the provider."""
        raise NotImplementedError
