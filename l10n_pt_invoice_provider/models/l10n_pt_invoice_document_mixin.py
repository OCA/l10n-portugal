# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from markupsafe import Markup

from odoo import api, exceptions, fields, models


class L10nPtInvoiceDocumentMixin(models.AbstractModel):
    """Fields and actions for models backed by a legal document provider."""

    _name = "l10n_pt.invoice.document.mixin"
    _description = "Legal Document Mixin"

    l10n_pt_doc_provider_id = fields.Many2one(
        "l10n_pt.invoice.provider.record",
        string="Legal Document Provider",
        ondelete="restrict",
        compute="_compute_l10n_pt_doc_provider_id",
        store=True,
        readonly=False,
        copy=False,
    )
    l10n_pt_doc_type = fields.Char(
        compute="_compute_l10n_pt_doc_type",
        store=True,
        readonly=False,
        copy=False,
    )
    l10n_pt_doc_id = fields.Char(string="Legal Document ID", copy=False, readonly=True)
    l10n_pt_doc_number = fields.Char(
        string="Legal Document Number", copy=False, readonly=True
    )
    l10n_pt_doc_permalink = fields.Char(
        string="Legal Document Link", copy=False, readonly=True
    )
    l10n_pt_doc_enabled = fields.Boolean(compute="_compute_l10n_pt_doc_enabled")

    def _compute_l10n_pt_doc_provider_id(self):
        # Set the provider record; extending models override this
        self.l10n_pt_doc_provider_id = False

    def _compute_l10n_pt_doc_type(self):
        for doc in self:
            provider = doc._l10n_pt_provider()
            doc.l10n_pt_doc_type = provider is not None and provider.get_document_type(
                doc
            )

    @api.depends("l10n_pt_doc_provider_id")
    def _compute_l10n_pt_doc_enabled(self):
        # Base floor: a provider is selected. Extending models restrict
        # this further — e.g. account.move requires the journal's
        # provider to also be configured (journal.l10n_pt_doc_enabled).
        for doc in self:
            doc.l10n_pt_doc_enabled = bool(doc.l10n_pt_doc_provider_id)

    def _l10n_pt_provider(self):
        self.ensure_one()
        Provider = self.env["l10n_pt.invoice.provider"]
        return Provider._get_provider(self.l10n_pt_doc_provider_id.code)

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
            provider.create_document(doc)

    def _l10n_pt_store_document(self, remote_id, number, permalink=None, *, extra=None):
        """Store the issued document identity; the only sanctioned write path.

        Providers call this once the provider API has created the legal
        document. ``extra`` carries provider-specific fields (environment,
        series scope, ...) written in the same transaction.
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
        if self.l10n_pt_doc_id:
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
                "l10n_pt_doc_permalink": permalink,
                **(extra or {}),
            }
        )

    def action_l10n_pt_send_email(self, ignore_no_config=False):
        for doc in self.filtered("l10n_pt_doc_enabled"):
            if not doc.l10n_pt_doc_id:
                raise exceptions.UserError(
                    self.env._(
                        "Document %(document)s has no legal document yet.",
                        document=doc.display_name,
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
            journal = doc.journal_id if "journal_id" in doc._fields else None
            if journal is not None and not provider.can_email_document(journal):
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider does not support "
                        "sending documents by email."
                    )
                )
            provider.email_document(doc, ignore_no_config=ignore_no_config)

    def action_l10n_pt_view_document(self):
        self.ensure_one()
        if self.l10n_pt_doc_permalink:
            return {
                "type": "ir.actions.act_url",
                "url": self.l10n_pt_doc_permalink,
                "target": "new",
            }

    def _l10n_pt_doc_post_message(self, provider_label):
        # Markup.format escapes interpolated values:
        # provider data can't inject markup into the chatter
        doc_link = Markup(
            "<a class='btn btn-info mr-2' target='new' href={link}>{name}</a>"
        ).format(
            link=self.l10n_pt_doc_permalink or "", name=self.env._("View Document")
        )
        self.message_post(
            body=Markup(
                self.env._(
                    "{provider} record has been created for this document:"
                    "<ul><li>Id: {doc_id}</li><li>{doc_link}</li></ul>"
                )
            ).format(
                provider=provider_label,
                doc_id=self.l10n_pt_doc_id or "",
                doc_link=doc_link,
            )
        )
