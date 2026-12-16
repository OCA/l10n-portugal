# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, exceptions, fields, models


class L10nPtFiscalDocument(models.Model):
    _name = "l10n_pt.fiscal.document"
    _description = "Reported Fiscal Document"
    _order = "date desc, id desc"

    provider = fields.Char(required=True)
    provider_account = fields.Char(required=True, default="-", copy=False)
    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
    )
    doc_type = fields.Selection(
        selection="_selection_l10n_pt_doc_type",
        string="Document Type",
        required=True,
    )
    document_kind = fields.Selection(
        selection=[
            ("invoice", "Invoice"),
            ("receipt", "Receipt"),
            ("transport", "Transport"),
            ("commercial", "Commercial"),
            ("other", "Other"),
        ],
        required=True,
        index=True,
        help="Normalized document family, set by the adapter at "
        "registration so consumers can filter without knowing the "
        "provider's doc_type vocabulary.",
    )
    remote_id = fields.Char(
        string="Provider Document ID",
        required=True,
        help="The document identifier on the provider side.",
    )
    name = fields.Char(string="Document Number")
    atcud = fields.Char()
    state = fields.Selection(
        selection=[
            ("done", "Done"),
            ("cancel", "Cancelled"),
        ],
        default="done",
        required=True,
    )
    cancel_reason = fields.Char(
        string="Cancellation Reason",
        copy=False,
        help="Reason sent to the provider when the document is "
        "annulled; kept for audit after cancellation.",
    )
    date = fields.Date()
    currency_id = fields.Many2one(
        "res.currency",
        required=True,
        default=lambda self: self.env.company.currency_id,
    )
    amount_total = fields.Monetary(string="Total")
    environment = fields.Char(
        help="Provider environment the document was issued in, "
        "e.g. sandbox or production.",
    )
    referencia_externa = fields.Char(
        help="Idempotency key sent to the provider at issuance, used "
        "to correlate the registry row with the provider's records "
        "and audit which payload produced the document.",
    )
    pdf_attachment_id = fields.Many2one(
        "ir.attachment",
        string="PDF",
        readonly=True,
        copy=False,
        help="PDF attachment of the fiscal document.",
    )
    preview_url = fields.Char(
        string="Preview URL",
        readonly=True,
        copy=False,
        help="External URL of the fiscal document on the provider "
        "side, used as fallback when no PDF was downloaded.",
    )
    related_ref = fields.Reference(
        string="Related Document",
        selection="_select_related_ref_models",
        index=True,
        help="The Odoo document this fiscal document was issued from.",
    )

    _unique_remote_document = models.Constraint(
        "UNIQUE(provider, provider_account, company_id, doc_type, remote_id)",
        "A fiscal document is registered only once per provider account.",
    )

    @api.model
    def _selection_l10n_pt_doc_type(self):
        """AT document type codes; providers or localizations can
        extend the list."""
        return [
            ("FT", "Invoice (FT)"),
            ("FS", "Simplified Invoice (FS)"),
            ("FR", "Invoice-Receipt (FR)"),
            ("NC", "Credit Note (NC)"),
            ("ND", "Debit Note (ND)"),
            ("RC", "Cash VAT Receipt (RC)"),
            ("RG", "Receipt (RG)"),
            ("GT", "Transport Document (GT)"),
            ("GR", "Dispatch Document (GR)"),
            ("GA", "Asset Movement Document (GA)"),
            ("GC", "Consignment Document (GC)"),
            ("GD", "Return Document (GD)"),
            ("CM", "Table Query (CM)"),
            ("CC", "Consignment Credit (CC)"),
            ("FC", "Consignment Invoice (FC)"),
            ("FO", "Worksheet (FO)"),
            ("NE", "Order Note (NE)"),
            ("OU", "Other Document (OU)"),
            ("OR", "Quotation (OR)"),
            ("PF", "Proforma Invoice (PF)"),
            ("RP", "Premium or Premium Receipt (RP)"),
            ("RE", "Reversal or Reversal Receipt (RE)"),
            ("CS", "Coinsurance Allocation (CS)"),
            ("LD", "Leader Coinsurance Allocation (LD)"),
            ("RA", "Accepted Reinsurance (RA)"),
        ]

    @api.model
    def _select_related_ref_models(self):
        """Document models a fiscal document may relate to.

        Lists the account sources this module depends on; bridge
        modules (stock, sale) extend the selection with the source
        models they orchestrate.
        """
        return [
            ("account.move", "Journal Entry"),
            ("account.payment", "Payment"),
        ]

    @api.model
    def _register_document(self, vals, source=None):
        """Store a provider-reported fiscal document.

        This is the only sanctioned write path: provider adapters call it
        once the remote document exists. It is idempotent on
        (provider, provider_account, company, doc_type, remote_id): a replay
        returns the stored row without changes.

        ``source`` is the Odoo document the fiscal document was issued
        from (e.g. the posted ``account.move``); the registry derives
        ``related_ref`` from it. Callers never pass ``related_ref`` in
        ``vals``. Without ``source`` the link is resolved from the
        provider identity stored on candidate documents.
        """
        vals = dict(vals)
        vals.pop("related_ref", None)
        missing = [
            key
            for key in ("provider", "doc_type", "document_kind", "remote_id")
            if not vals.get(key)
        ]
        if missing:
            raise exceptions.ValidationError(
                self.env._(
                    "Cannot register a fiscal document: missing %(fields)s.",
                    fields=", ".join(missing),
                )
            )
        documents = self.sudo()
        document = documents.search(
            [
                ("provider", "=", vals.get("provider")),
                ("provider_account", "=", vals.get("provider_account") or "-"),
                ("company_id", "=", vals.get("company_id")),
                ("doc_type", "=", vals.get("doc_type")),
                ("remote_id", "=", vals.get("remote_id")),
            ],
            limit=1,
        )
        if document:
            return document
        if source is not None and source._name not in dict(
            self._select_related_ref_models()
        ):
            raise exceptions.ValidationError(
                self.env._(
                    "Cannot link a fiscal document to %(model)s: add the "
                    "model to _select_related_ref_models first.",
                    model=source._name,
                )
            )
        vals["related_ref"] = self._l10n_pt_related_ref(vals, source)
        vals["provider_account"] = vals.get("provider_account") or "-"
        return documents.create(vals)

    @api.model
    def _l10n_pt_related_ref(self, vals, source=None):
        """Resolve the ``related_ref`` value for a registration."""
        if source:
            return f"{source._name},{source.id}"
        return self._resolve_related_ref(vals)

    @api.model
    def _resolve_related_ref(self, vals):
        """Find the Odoo document carrying the same provider identity.

        Candidates are the models in ``_select_related_ref_models``;
        a model only matches when it exposes ``l10n_pt_doc_id`` (the
        provider document id stored by ``l10n_pt_account_fiscal_provider``),
        which keeps this module independent of that contract. A
        unique match across all candidates links; none or several
        leave the document unlinked.
        """
        remote_id = vals.get("remote_id")
        if not remote_id:
            return False
        match = None
        for model_name, _label in self._select_related_ref_models():
            model = self.env[model_name]
            if "l10n_pt_doc_id" not in model._fields:
                continue
            domain = [("l10n_pt_doc_id", "=", remote_id)]
            if "company_id" in model._fields and vals.get("company_id"):
                domain.append(("company_id", "=", vals["company_id"]))
            if "l10n_pt_doc_provider_id" in model._fields:
                domain.append(
                    ("l10n_pt_doc_provider_id.code", "=", vals.get("provider"))
                )
            found = model.search(domain, limit=2)
            if len(found) > 1 or (found and match):
                return False
            if found:
                match = found
        if match:
            return f"{match._name},{match.id}"
        return False

    @api.model
    def _documents_for_refs(self, refs, state=None, remote_id=None):
        """Return the documents linked to the given ``related_ref`` values.

        ``refs`` are ``"model,id"`` strings (e.g. ``"account.move,42"``);
        ``state`` optionally restricts to one lifecycle state and
        ``remote_id`` to one provider document. Reads run as sudo:
        callers use this for guards and counts on records they may not
        own.
        """
        domain = [("related_ref", "in", list(refs))]
        if state:
            domain.append(("state", "=", state))
        if remote_id:
            domain.append(("remote_id", "=", remote_id))
        return self.sudo().search(domain)

    def action_cancel(self):
        """Mirror a confirmed remote annulment into the local state.

        This only flips the registry row — it does NOT void anything on
        the provider. Providers call it after the remote transition
        succeeded; users must go through
        ``action_l10n_pt_cancel_document`` so the remote document is
        annulled first. It stays a plain public method because the
        provider hooks run under the caller's access rights.
        """
        self.filtered(lambda doc: doc.state == "done").state = "cancel"

    def action_l10n_pt_cancel_document(self):
        """Void this fiscal document on its provider ("anular").

        Unlike the source-level cancel, which voids every document of
        the source record, this annuls only the remote document behind
        this registry row.
        """
        self.ensure_one()
        self.check_access("write")
        if self.state != "done":
            raise exceptions.UserError(
                self.env._("%s is not an issued fiscal document.", self.display_name)
            )
        if "l10n_pt.fiscal.provider" not in self.env:
            raise exceptions.UserError(
                self.env._("No legal document provider is installed.")
            )
        provider = self.env["l10n_pt.fiscal.provider"]._get_provider(self.provider)
        if not provider:
            raise exceptions.UserError(
                self.env._(
                    "The %(provider)s legal document provider is not installed.",
                    provider=self.provider,
                )
            )
        # The reason travels in the context, the same channel the
        # source-level cancel wizards use.
        provider.with_context(
            l10n_pt_doc_cancel_reason=self.cancel_reason
        )._cancel_fiscal_document_row(self)

    def action_open_related_document(self):
        """Open the Odoo document this fiscal document was issued from."""
        self.ensure_one()
        if not self.related_ref:
            return {"type": "ir.actions.act_window_close"}
        return {
            "type": "ir.actions.act_window",
            "name": self.related_ref.display_name,
            "res_model": self.related_ref._name,
            "res_id": self.related_ref.id,
            "view_mode": "form",
            "views": [(False, "form")],
            "target": "current",
        }

    def action_preview(self):
        """Open the fiscal document PDF, falling back to the
        provider-side preview URL when no PDF was downloaded."""
        self.ensure_one()
        attachment = self.pdf_attachment_id
        if (
            not attachment
            and (related := self.related_ref)
            and ("invoice_pdf_report_id" in related._fields)
        ):
            # The registry row may predate the move's stored provider
            # PDF; the related document is the canonical attachment.
            attachment = related.invoice_pdf_report_id
        if attachment:
            return {
                "type": "ir.actions.act_url",
                "url": f"/web/content/{attachment.id}?download=true",
                "target": "self",
            }
        if self.preview_url:
            return {
                "type": "ir.actions.act_url",
                "url": self.preview_url,
                "target": "new",
            }
        raise exceptions.UserError(
            self.env._("No PDF is available for %(doc)s.", doc=self.display_name)
        )
