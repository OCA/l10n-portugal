# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import common


@common.tagged("post_install", "-at_install")
class TestNonPtCompanyCredentials(common.TransactionCase):
    """Regression: writing InvoiceXpress credentials on a non-Portuguese
    company crashed with "Legal document providers can only be set on
    operation types of Portuguese companies".

    The credentials write hook applied the provider default to the
    company's outgoing operation types unconditionally, and the framework
    country constraint rejected the write — making a plain settings edit
    on any non-PT company fail. The hook now skips companies whose fiscal
    country is not Portugal, mirroring the constraint.
    """

    def test_credentials_on_non_pt_company_do_not_configure_types(self):
        """A non-PT company can hold credentials without fiscal defaults."""
        company = self.env.company
        company.account_fiscal_country_id = self.env.ref("base.us").id

        company.write(
            {
                "invoicexpress_account_name": "ACCOUNT",
                "invoicexpress_api_key": "APIKEY",
            }
        )

        configured = self.env["stock.picking.type"].search_count(
            [
                ("company_id", "=", company.id),
                ("l10n_pt_doc_provider_id", "!=", False),
            ]
        )
        self.assertEqual(configured, 0)
