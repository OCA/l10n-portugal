# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import exceptions, fields
from odoo.tests import common


class TestVATPT(common.TransactionCase):
    def setUp(self):
        super().setUp()
        Journal = self.env["account.journal"]
        # Dedicated journal: existing ones may carry a fiscal provider
        # whose issuance would fire on post.
        self.sale_journal = Journal.create(
            {
                "name": "Customer Invoices",
                "type": "sale",
                "code": "CSINV",
                "company_id": self.env.company.id,
            }
        )
        self.AccountMove = self.env["account.move"]
        self.ResPartner = self.env["res.partner"]
        self.pt_country = self.env.ref("base.pt")
        self.partnerA = self.ResPartner.create(
            {
                "name": "Customer A",
                "country_id": self.pt_country.id,
                "city": "Porto",
                "zip": "2000-555",
            }
        )
        self.income = self.env["account.account"].create(
            {
                "code": "L10NPTV",
                "name": "Test income",
                "account_type": "income",
            }
        )

    def _new_pt_tax(self, amount, exemption_reason=None, chart_load=False):
        tax_group = self.env["account.tax.group"].create(
            {"name": f"IVA {amount}%", "country_id": self.pt_country.id}
        )
        Tax = self.env["account.tax"]
        if chart_load:
            Tax = Tax.with_context(chart_template_load=True)
        return Tax.create(
            {
                "name": f"IVA {amount}%",
                "amount": amount,
                "type_tax_use": "sale",
                "country_id": self.pt_country.id,
                "tax_group_id": tax_group.id,
                "l10n_pt_tax_exemption_reason": exemption_reason,
            }
        )

    def _new_invoice(self, taxes):
        return self.AccountMove.create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partnerA.id,
                "journal_id": self.sale_journal.id,
                "invoice_date": fields.Date.today(),
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": "Test line",
                            "quantity": 1.0,
                            "price_unit": 100.0,
                            "account_id": self.income.id,
                            "tax_ids": [(6, 0, taxes.ids)],
                        },
                    )
                ],
            }
        )

    def _make_legacy_exempt_tax(self):
        # Simulate a PT tax stored before the exemption reason rule:
        # the tax-level constraint only guards writes, so clear the
        # reason directly to leave a reason-less 0% tax behind.
        tax = self._new_pt_tax(0.0, exemption_reason="M07")
        self.env.cr.execute(
            "UPDATE account_tax SET l10n_pt_tax_exemption_reason = NULL WHERE id = %s",
            [tax.id],
        )
        tax.invalidate_recordset()
        return tax

    def test_exempt_tax_requires_reason(self):
        """A PT tax charging 0% cannot be saved without an exemption reason."""
        self.env.company.account_fiscal_country_id = self.pt_country
        with self.assertRaises(exceptions.ValidationError):
            self._new_pt_tax(0.0)
        exempt_tax = self._new_pt_tax(0.0, exemption_reason="M07")
        self.assertEqual(exempt_tax.l10n_pt_tax_exemption_reason, "M07")

    def test_exempt_tax_reason_change_validated(self):
        """Zeroing a PT tax's rate or clearing its reason is refused."""
        self.env.company.account_fiscal_country_id = self.pt_country
        tax = self._new_pt_tax(23.0)
        with self.assertRaises(exceptions.ValidationError):
            tax.amount = 0.0
        tax.l10n_pt_tax_exemption_reason = "M07"
        tax.amount = 0.0
        with self.assertRaises(exceptions.ValidationError):
            tax.l10n_pt_tax_exemption_reason = False

    def test_post_legacy_exempt_tax_requires_reason(self):
        """Posting a PT invoice fails while a legacy exempt tax lacks a reason."""
        self.env.company.account_fiscal_country_id = self.pt_country
        exempt_tax = self._make_legacy_exempt_tax()
        invoice = self._new_invoice(exempt_tax)
        with self.assertRaises(exceptions.ValidationError):
            invoice.action_post()
        exempt_tax.l10n_pt_tax_exemption_reason = "M07"
        invoice.action_post()
        self.assertEqual(invoice.state, "posted")

    def test_post_mixed_tax_requires_reason(self):
        """A line mixing a 0% tax with a nonzero tax cannot bypass the check."""
        self.env.company.account_fiscal_country_id = self.pt_country
        exempt_tax = self._make_legacy_exempt_tax()
        reduced_tax = self._new_pt_tax(6.0)
        invoice = self._new_invoice(exempt_tax + reduced_tax)
        with self.assertRaises(exceptions.ValidationError):
            invoice.action_post()
        exempt_tax.l10n_pt_tax_exemption_reason = "M07"
        invoice.action_post()
        self.assertEqual(invoice.state, "posted")

    def test_chart_load_exempt_tax_without_reason(self):
        """Exempt taxes loaded by a chart template may lack a reason."""
        self.env.company.account_fiscal_country_id = self.pt_country
        tax = self._new_pt_tax(0.0, chart_load=True)
        self.assertFalse(tax.l10n_pt_tax_exemption_reason)

    def test_chart_template_tax_group_data(self):
        """The PT chart template carries region and category per tax group."""
        data = self.env["account.chart.template"]._get_pt_account_tax_group()
        self.assertEqual(len(data), 10)
        self.assertEqual(
            data["tax_group_iva_23"],
            {"l10n_pt_tax_region": "PT", "l10n_pt_tax_category": "N"},
        )
        self.assertEqual(
            data["tax_group_iva_0"],
            {"l10n_pt_tax_region": "PT-ALL", "l10n_pt_tax_category": "E"},
        )
