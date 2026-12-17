# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import re

import requests

from odoo import exceptions, fields, models


def _normalize_vat_number(vat, country_code):
    """Bare alphanumeric VAT, without the country prefix when present."""
    number = re.sub(r"[^0-9A-Za-z]", "", vat or "").upper()
    if country_code and number.startswith(country_code.upper()):
        number = number[len(country_code) :]
    return number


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
    invoicexpress_auto_receipt = fields.Boolean(
        related="company_id.invoicexpress_auto_receipt",
        readonly=False,
    )
    invoicexpress_sync_contact_details = fields.Boolean(
        related="company_id.invoicexpress_sync_contact_details",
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
            message, ntype = self._l10n_pt_invoicexpress_vat_check(provider, journal)
        return self._l10n_pt_invoicexpress_test_result(message, ntype)

    def _l10n_pt_invoicexpress_vat_check(self, provider, journal):
        """Success result for the connection test, with the VAT check.

        The v3 accounts endpoint exposes the fiscal id the API key
        belongs to: a mismatch with the Odoo company VAT means documents
        would be certified under the wrong company, so it is a warning
        rather than a success. The account lookup itself is best-effort
        — the connection is already proven by the taxes probe.
        """
        success = self.env._("InvoiceXpress connection successful.")
        company_vat = self.company_id.vat
        if not company_vat:
            return success, "success"
        try:
            response = provider._call(journal, "api/v3/accounts", raise_errors=False)
        except (exceptions.UserError, requests.RequestException):
            return success, "success"
        if response.status_code != 200:
            return success, "success"
        try:
            account = response.json().get("account") or {}
        except ValueError:
            return success, "success"
        fiscal_id = account.get("fiscal_id")
        if not fiscal_id:
            return success, "success"
        country = (
            self.company_id.account_fiscal_country_id or self.company_id.country_id
        )
        country_code = country.code or ""
        odoo_vat = _normalize_vat_number(company_vat, country_code)
        remote_vat = _normalize_vat_number(fiscal_id, country_code)
        if odoo_vat == remote_vat:
            return (
                self.env._(
                    "InvoiceXpress connection successful; the company VAT "
                    "number matches the account."
                ),
                "success",
            )
        return (
            self.env._(
                "The connection works, but the company VAT %(odoo_vat)s does "
                "not match the InvoiceXpress account VAT %(remote_vat)s: "
                "documents would be certified under the wrong company.",
                odoo_vat=company_vat,
                remote_vat=fiscal_id,
            ),
            "warning",
        )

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
