# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, exceptions, fields, models

from odoo.addons.account.tools.after_commit import after_commit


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

    def _prepare_invoicexpress_lines(self):
        # FIXME: set user lang, based on country?
        lines = self._get_invoicexpress_product_lines()
        # Ensure Taxes are created on InvoiceXpress
        lines.mapped("tax_ids").action_invoicexpress_tax_create(journal=self.journal_id)
        return [line._prepare_invoicexpress_line() for line in lines]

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
            currency_rate = self.env["res.currency"]._get_conversion_rate(
                self.company_id.currency_id,
                self.currency_id,
                self.company_id,
                invoice_date,
            )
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
            price_unit = self.currency_id._convert(
                price_unit,
                company.currency_id,
                company,
                self.move_id.invoice_date
                or self.move_id.date
                or fields.Date.context_today(self),
            )
        tax = self.tax_ids
        return {
            "name": self.product_id.default_code or self.product_id.display_name,
            "description": self._get_invoicexpress_descr(),
            "unit_price": price_unit,
            "quantity": self.quantity,
            "discount": self.discount,
            "tax": {"name": tax.name, "value": tax.amount},
        }

    def _get_invoicexpress_descr(self):
        """
        Remove Odoo product code from description,
        since it is already presented in a the Code column
        """
        res = self.name
        ref = self.product_id.default_code
        prefix = f"[{ref}] "
        if ref and self.name.startswith(prefix):
            res = self.name[len(prefix) :]
        return res
