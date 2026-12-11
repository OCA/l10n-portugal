# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import requests

from odoo import exceptions, fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    invoicexpress_account_name = fields.Char(
        related="company_id.invoicexpress_account_name",
        readonly=False,
    )
    invoicexpress_api_key = fields.Char(
        related="company_id.invoicexpress_api_key",
        readonly=False,
    )

    def action_l10n_pt_invoicexpress_test_connection(self):
        self.ensure_one()
        provider = self.env["l10n_pt.fiscal.provider"]._get_provider("invoicexpress")
        if not provider:
            raise exceptions.UserError(
                self.env._(
                    "The InvoiceXpress provider is not registered; "
                    "reinstall the module or contact your administrator."
                )
            )
        # _call resolves credentials from the journal's company.
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.company_id.id)], limit=1
        )
        if not journal:
            raise exceptions.UserError(
                self.env._(
                    "Create an accounting journal before testing "
                    "the InvoiceXpress connection."
                )
            )
        try:
            response = provider._call(journal, "taxes.json", raise_errors=False)
        except exceptions.UserError as error:
            return self._l10n_pt_invoicexpress_test_result(str(error), "warning")
        except requests.RequestException:
            return self._l10n_pt_invoicexpress_test_result(
                self.env._("Could not connect to InvoiceXpress."), "warning"
            )
        message = False
        ntype = "success"
        if response.status_code != 200:
            message = self.env._(
                "InvoiceXpress answered HTTP %(status)s.",
                status=response.status_code,
            )
            ntype = "warning"
        else:
            try:
                payload = response.json()
            except ValueError:
                payload = None
            if not isinstance(payload, dict) or not isinstance(
                payload.get("taxes"), list
            ):
                message = self.env._(
                    "InvoiceXpress answered with an unexpected response."
                )
                ntype = "warning"
        if message is False:
            message = self.env._("InvoiceXpress connection successful.")
        return self._l10n_pt_invoicexpress_test_result(message, ntype)

    def _l10n_pt_invoicexpress_test_result(self, message, ntype):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("InvoiceXpress connection test"),
                "message": message,
                "type": ntype,
                "sticky": ntype == "warning",
            },
        }
