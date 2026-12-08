# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import exceptions, fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    l10n_pt_faturacerto_api_key = fields.Char(
        related="company_id.l10n_pt_faturacerto_api_key",
        readonly=False,
    )
    l10n_pt_faturacerto_environment = fields.Selection(
        related="company_id.l10n_pt_faturacerto_environment",
        readonly=False,
    )
    l10n_pt_faturacerto_empresa_id = fields.Integer(
        related="company_id.l10n_pt_faturacerto_empresa_id",
        readonly=False,
    )
    l10n_pt_faturacerto_log_requests = fields.Boolean(
        related="company_id.l10n_pt_faturacerto_log_requests",
        readonly=False,
    )
    l10n_pt_faturacerto_pdf_iban = fields.Char(
        related="company_id.l10n_pt_faturacerto_pdf_iban",
        readonly=False,
    )

    def action_l10n_pt_faturacerto_sync_pdf(self):
        self.ensure_one()
        provider = self.env["l10n_pt.fiscal.provider"]._get_provider("faturacerto")
        if not provider:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto provider is not registered; "
                    "reinstall the module or contact your administrator."
                )
            )
        provider.with_company(self.company_id)._sync_pdf_iban()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("PDF settings synced"),
                "message": self.env._(
                    "The FaturaCerto PDF IBAN was updated for %(company)s.",
                    company=self.company_id.display_name,
                ),
                "type": "success",
                "sticky": False,
            },
        }

    def action_l10n_pt_faturacerto_sync_series(self):
        self.ensure_one()
        provider = self.env["l10n_pt.fiscal.provider"]._get_provider("faturacerto")
        if not provider:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto provider is not registered; "
                    "reinstall the module or contact your administrator."
                )
            )
        written = provider.with_company(self.company_id)._sync_document_series()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Document series synced"),
                "message": self.env._(
                    "%(count)s FaturaCerto series mirrored for %(company)s.",
                    count=written,
                    company=self.company_id.display_name,
                ),
                "type": "success",
                "sticky": False,
            },
        }
