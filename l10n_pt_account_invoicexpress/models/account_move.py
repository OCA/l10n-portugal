# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import re

from lxml import html as lxml_html

from odoo import api, exceptions, fields, models

from odoo.addons.account.tools.after_commit import after_commit

# Free-text invoice lines are issued on a dedicated item: the API has
# no text lines, so the text goes into ``description`` at zero price,
# mirroring the FaturaCerto adapter.
TEXT_LINE_TYPES = ("line_note", "line_section", "line_subsection")
TEXT_ITEM_NAME = "Text"
TEXT_ITEM_MAX_DESCRIPTION = 200


def _html_to_api_text(html):
    """Plain text for the InvoiceXpress API.

    Line names are HTML fields: the sanitizer serializes markup and
    entities (e.g. the non-breaking space ``format_amount`` inserts
    before the currency symbol becomes a literal ``&nbsp;``).
    ``html2plaintext`` is email-oriented and decorates emphasis with
    markdown markers, so the flattening is done here: block-level
    markup becomes line breaks, inline tags vanish, entities are
    decoded, and the non-breaking space normalizes to a regular one —
    it is a presentation detail meaningless in the API text.
    """
    if not (html and html.strip()):
        return ""
    text = re.sub(r"<br\s*/?>", "\n", html)
    text = re.sub(r"</(?:p|div|li|h[1-6])\s*>", "\n", text)
    text = lxml_html.fromstring(text).text_content()
    text = text.replace("\xa0", " ")
    lines = (line.strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


class AccountMove(models.Model):
    _inherit = "account.move"

    invoicexpress_provider_code = fields.Selection(
        related="l10n_pt_doc_provider_id.code"
    )
    invoicexpress_tax_exemption = fields.Char(
        string="InvoiceXpress VAT Exemption",
        compute="_compute_invoicexpress_tax_exemption",
    )
    invoicexpress_remote_doc_type = fields.Char(
        string="InvoiceXpress Remote Document Type",
        copy=False,
        readonly=True,
        help="Provider-side document vocabulary used for remote calls; "
        "differs from the AT code for legacy VAT MOSS documents.",
    )
    invoicexpress_draft_id = fields.Char(
        string="InvoiceXpress Draft ID",
        copy=False,
        readonly=True,
        help="Remote draft document mirrored for print previews; "
        "finalized in place at issuance or deleted remotely when the "
        "invoice is cancelled or deleted.",
    )

    def button_cancel(self):
        res = super().button_cancel()
        # Draft previews mirror remotely: cancelling the invoice deletes
        # the remote draft. Best-effort — a provider outage must never
        # block the local cancel.
        for move in self.filtered(lambda m: m.invoicexpress_draft_id):
            provider = move._l10n_pt_provider()
            if provider and provider.code == "invoicexpress":
                provider._delete_remote_draft(move)
        return res

    def unlink(self):
        # Draft previews mirror remotely: deleting the invoice deletes
        # the remote draft — before the local rows go, while the remote
        # ids are still readable. Best-effort, as on cancel.
        for move in self.filtered(lambda m: m.invoicexpress_draft_id):
            provider = move._l10n_pt_provider()
            if provider and provider.code == "invoicexpress":
                provider._delete_remote_draft(move)
        return super().unlink()

    @api.depends(
        "invoice_line_ids.display_type",
        "invoice_line_ids.tax_ids.amount",
        "invoice_line_ids.tax_ids.amount_type",
        "invoice_line_ids.tax_ids.l10n_pt_tax_exemption_reason",
    )
    def _compute_invoicexpress_tax_exemption(self):
        for move in self:
            codes = move._get_invoicexpress_exemption_codes()
            move.invoicexpress_tax_exemption = codes[0] if len(codes) == 1 else False

    def _get_invoicexpress_exemption_codes(self):
        taxes = self._get_invoicexpress_product_lines().tax_ids.filtered(
            lambda tax: tax.amount_type != "group" and tax.amount == 0
        )
        return sorted(set(taxes.mapped("l10n_pt_tax_exemption_reason")) - {False})

    def _get_invoicexpress_product_lines(self):
        return self.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )

    @api.constrains("journal_id", "company_id")
    def _check_invoicexpress_doctype_config(self):
        # Ensure Journal configuration was not forgotten.
        for invoice in self.filtered(lambda x: x.journal_id.type == "sale"):
            if (
                invoice.journal_id.l10n_pt_doc_provider_id.code == "invoicexpress"
                and not invoice.journal_id.invoicexpress_doc_type
            ):
                raise exceptions.UserError(
                    self.env._(
                        "Journal %(journal)s is missing the InvoiceXpress"
                        " document type configuration!",
                        journal=invoice.journal_id.display_name,
                    )
                )

    def _get_invoicexpress_issue_lines(self):
        """Lines sent to InvoiceXpress, in document order.

        Product documents carry product lines plus non-empty text
        lines; rectificativos (NC/ND) carry product lines only,
        mirroring the FaturaCerto adapter.
        """
        # invoice_line_ids is unordered (comodel _order); the document
        # sequence is what the user sees on the invoice.
        lines = self.invoice_line_ids.sorted(key=lambda line: (line.sequence, line.id))
        if self.l10n_pt_doc_type in ("NC", "ND"):
            return lines.filtered(lambda line: line.display_type == "product")
        return lines.filtered(
            lambda line: (
                line.display_type == "product"
                or (line.display_type in TEXT_LINE_TYPES and (line.name or "").strip())
            )
        )

    def _prepare_invoicexpress_lines(self):
        # FIXME: set user lang, based on country?
        lines = self._get_invoicexpress_issue_lines()
        # Ensure Taxes are created on InvoiceXpress
        lines.mapped("tax_ids").action_invoicexpress_tax_create(journal=self.journal_id)
        # Text lines carry no tax of their own; they mirror the first
        # product line's tax — the value is zero either way.
        reference_tax = lines.filtered(lambda line: line.display_type == "product")[
            :1
        ].tax_ids[:1]
        items = []
        for line in lines:
            if line.display_type == "product":
                items.append(line._prepare_invoicexpress_line())
            else:
                items.append(line._prepare_invoicexpress_text_line(reference_tax))
        return items

    def _get_invoicexpress_partner(self):
        # Hook to customize the "client" values to use
        return self.commercial_partner_id

    def _prepare_invoicexpress_vals(self):
        self.ensure_one()
        self._validate_invoicexpress_nonnegative_lines()
        exempt_code = self._validate_invoicexpress_tax_exemption()
        # invoice_date may be empty on documents posted outside the
        # standard flow; the accounting date is the effective fallback,
        # matching ``_register_fiscal_document``.
        invoice_date = self.invoice_date or self.date or fields.Date.context_today(self)
        invoice_date_due = self.invoice_date_due or invoice_date
        debit_origin = (
            self.debit_origin_id
            if self.move_type == "out_invoice"
            else self.env["account.move"]
        )
        debit_reference = (
            self._prepare_invoicexpress_debit_reference(debit_origin)
            if debit_origin or self.l10n_pt_doc_type == "ND"
            else {}
        )
        customer = self._get_invoicexpress_partner()
        customer_vals = customer.set_invoicexpress_contact(journal=self.journal_id)
        items = self._prepare_invoicexpress_lines()
        # Deterministic idempotency key: a repost after a mid-issuance
        # failure resends the same uid instead of minting a duplicate.
        proprietary_uid = f"ODOO-{self.id}"
        invoice_data = {
            "invoice": {
                "date": invoice_date.strftime("%d/%m/%Y"),
                "due_date": invoice_date_due.strftime("%d/%m/%Y"),
                "reference": self.ref or "",
                **debit_reference,
                "client": customer_vals,
                "observations": self.narration or "",
                "items": items,
            },
            "proprietary_uid": proprietary_uid,
        }
        if exempt_code:
            invoice_data["invoice"]["tax_exemption"] = exempt_code
        if self.company_id.currency_id != self.currency_id:
            currency_rate = self._get_invoicexpress_currency_rate(invoice_date)
            invoice_data["invoice"].update(
                {"currency_code": self.currency_id.name, "rate": str(currency_rate)}
            )
        if self.l10n_pt_doc_type == "NC":
            # For standalone credit notes (invoices created outside InvoiceXpress)
            # Use ref field for it contains the invoice series/number
            reversed_entry = self.reversed_entry_id
            owner_invoice_num = (
                reversed_entry.l10n_pt_doc_id
                if reversed_entry.l10n_pt_doc_provider_id.code == "invoicexpress"
                else False
            )
            if self.ref and not owner_invoice_num:
                invoice_data["raw_owner_invoice"] = self.ref
            # For credit notes referencing invoices created in InvoiceXpress
            elif owner_invoice_num:
                invoice_data["invoice"]["owner_invoice_id"] = owner_invoice_num
        return invoice_data

    def _get_invoicexpress_currency_rate(self, date):
        """Company→document currency rate sent to InvoiceXpress.

        Honors a manually overridden ``invoice_currency_rate`` so the
        certified document matches the amounts Odoo booked; falls back
        to the market rate at ``date``.
        """
        self.ensure_one()
        if self.invoice_currency_rate:
            return self.invoice_currency_rate
        return self.env["res.currency"]._get_conversion_rate(
            self.company_id.currency_id,
            self.currency_id,
            self.company_id,
            date,
        )

    def _prepare_invoicexpress_debit_reference(self, origin):
        if not origin or origin.state != "posted":
            raise exceptions.UserError(
                self.env._(
                    "An InvoiceXpress debit note must be linked to a posted "
                    "original document."
                )
            )
        if self.l10n_pt_doc_type != "ND":
            raise exceptions.UserError(
                self.env._(
                    "Set the legal document type to debit note for an "
                    "InvoiceXpress debit note."
                )
            )
        if origin.l10n_pt_doc_provider_id.code == "invoicexpress":
            # Credentials are company-scoped: a debit note can only link
            # an original issued on the same company's InvoiceXpress
            # account.
            if not origin.l10n_pt_doc_id or origin.company_id != self.company_id:
                raise exceptions.UserError(
                    self.env._(
                        "The original document must have been issued by the "
                        "same InvoiceXpress account."
                    )
                )
            return {"owner_invoice_id": origin.l10n_pt_doc_id}
        return {"raw_owner_invoice": origin.l10n_pt_doc_number or origin.name}

    def _validate_invoicexpress_nonnegative_lines(self):
        for line in self._get_invoicexpress_product_lines():
            if line.price_unit < 0 or line.quantity < 0:
                raise exceptions.UserError(
                    self.env._(
                        "InvoiceXpress does not accept a negative unit price or "
                        "quantity on line %(line)s.",
                        line=line.name,
                    )
                )

    def _validate_invoicexpress_tax_exemption(self):
        codes = self._get_invoicexpress_exemption_codes()
        if len(codes) > 1:
            raise exceptions.UserError(
                self.env._(
                    "InvoiceXpress accepts one VAT exemption reason per document. "
                    "Split this invoice: its lines use %(codes)s.",
                    codes=", ".join(codes),
                )
            )
        for line in self._get_invoicexpress_product_lines():
            tax = line.tax_ids
            if len(tax) != 1 or tax.amount_type == "group":
                raise exceptions.UserError(
                    self.env._(
                        "InvoiceXpress requires one tax per invoice line. "
                        "Set a single tax on %(line)s.",
                        line=line.name,
                    )
                )
            if tax.amount == 0 and not tax.l10n_pt_tax_exemption_reason:
                raise exceptions.UserError(
                    self.env._(
                        "Set a VAT exemption reason on the zero-rate tax %(tax)s "
                        "before sending this invoice to InvoiceXpress.",
                        tax=tax.display_name,
                    )
                )
        return codes[0] if codes else False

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

    @after_commit
    def _l10n_pt_settle_document(self):
        self.ensure_one()
        if not self.l10n_pt_doc_id:
            return
        provider = self._l10n_pt_provider()
        if provider is not None and provider.code == "invoicexpress":
            provider._settle_document(self)


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _prepare_invoicexpress_line(self):
        self.ensure_one()
        company = self.company_id
        price_unit = self.price_unit
        # InvoiceXpress expects unit prices in EUR; use the company currency.
        if self.currency_id != company.currency_id:
            move = self.move_id
            rate = move._get_invoicexpress_currency_rate(
                move.invoice_date or move.date or fields.Date.context_today(self)
            )
            price_unit = price_unit / rate
        tax = self.tax_ids
        return {
            "name": self.product_id.default_code or self.product_id.display_name,
            "description": self._get_invoicexpress_descr(),
            "unit_price": price_unit,
            "quantity": self.quantity,
            "discount": self.discount,
            "tax": {"name": tax.name, "value": tax.amount},
        }

    def _prepare_invoicexpress_text_line(self, tax_line):
        """Zero-price item carrying a section/note text line.

        The API has no text lines, so the text rides a dedicated item
        at quantity 1 and price 0; ``tax_line`` mirrors the document's
        first product line tax.
        """
        self.ensure_one()
        item = {
            "name": TEXT_ITEM_NAME,
            "description": _html_to_api_text(self.name)[:TEXT_ITEM_MAX_DESCRIPTION],
            "unit_price": 0,
            "quantity": 1,
            "discount": 0,
        }
        if tax_line:
            item["tax"] = {"name": tax_line.name, "value": tax_line.amount}
        return item

    def _get_invoicexpress_descr(self):
        # Remove the Odoo product code from the description, since it
        # is already presented in the Code column; line names are HTML,
        # so the text is flattened for the API before the prefix strip.
        res = _html_to_api_text(self.name)
        ref = self.product_id.default_code
        prefix = f"[{ref}] "
        if ref and res.startswith(prefix):
            res = res[len(prefix) :]
        return res
