# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, models


class Company(models.Model):
    _inherit = "res.company"

    def _update_default_doctype(self):
        """
        When enabling InvoiceXpress, apply defaults
        to existing delivery/outgoing operation Types
        that don't have a doc type set yet.
        """
        Provider = self.env["l10n_pt.fiscal.provider"]
        provider = Provider._get_provider("invoicexpress")
        if not provider:
            return
        # Fiscal providers only apply to Portuguese companies; writing
        # credentials on any other must not fail the operation type
        # country constraint.
        for company in self.filtered(
            lambda c: (
                c.invoicexpress_account_name
                and c.invoicexpress_api_key
                and c.account_fiscal_country_id.code == "PT"
            )
        ):
            pick_types_todo = self.env["stock.picking.type"].search(
                [
                    ("company_id", "=", company.id),
                    ("l10n_pt_doc_provider_id", "=", False),
                    ("code", "=", "outgoing"),
                ]
            )
            for picktype in pick_types_todo:
                picktype.write(
                    {
                        "l10n_pt_doc_provider_id": provider.id,
                        "l10n_pt_doc_type": "GT",
                    }
                )

    @api.model
    def create_multi(self, vals_list):
        res = super().create_multi(vals_list)
        for vals in vals_list:
            if [
                x in vals
                for x in ("invoicexpress_account_name", "invoicexpress_api_key")
            ]:
                res._update_default_doctype()
        return res

    def write(self, vals):
        res = super().write(vals)
        if [x in vals for x in ("invoicexpress_account_name", "invoicexpress_api_key")]:
            self._update_default_doctype()
        return res
