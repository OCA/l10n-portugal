# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, exceptions, fields, models


class L10nPtInvoiceProviderRecord(models.Model):
    _name = "l10n_pt.invoice.provider.record"
    _description = "Legal Document Provider Registration"
    _order = "name, id"

    name = fields.Char(required=True)
    code = fields.Char(required=True, readonly=True, copy=False)
    active = fields.Boolean(default=True)
    _unique_code = models.Constraint(
        "UNIQUE(code)", "A legal document provider code must be unique."
    )

    @api.model
    def _register_provider(self, code):
        implementation = self.env["l10n_pt.invoice.provider"]._get_provider(code)
        if implementation is None:
            raise exceptions.UserError(
                self.env._(
                    "The legal document provider %(code)s is not installed.", code=code
                )
            )
        records = self.sudo().with_context(active_test=False)
        record = records.search([("code", "=", code)], limit=1)
        if record:
            record.active = True
            return record
        return records.create({"code": code, "name": implementation._description})

    @api.model
    def _register_hook(self):
        # Archive records whose adapter is not installed; adapters come and
        # go only through module (un)installation, which rebuilds the
        # registry and replays this hook.
        codes = self.env["l10n_pt.invoice.provider"]._provider_codes()
        records = self.sudo().with_context(active_test=False)
        stale = records.search([("active", "=", True), ("code", "not in", codes)])
        stale.write({"active": False})
        missing = records.search([("active", "=", False), ("code", "in", codes)])
        missing.write({"active": True})

    def write(self, vals):
        if "code" in vals and any(record.code != vals["code"] for record in self):
            raise exceptions.UserError(
                self.env._("The legal document provider code cannot be changed.")
            )
        return super().write(vals)
