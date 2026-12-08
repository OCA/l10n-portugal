# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_pt_faturacerto_api_key = fields.Char(
        string="FaturaCerto API Key",
        groups="base.group_system",
        copy=False,
    )
    l10n_pt_faturacerto_environment = fields.Selection(
        [("sandbox", "Sandbox"), ("production", "Production")],
        string="FaturaCerto Environment",
        default="sandbox",
        required=True,
    )
    l10n_pt_faturacerto_empresa_id = fields.Integer(
        string="FaturaCerto Company ID",
        help="Only for white-label partner tokens: the FaturaCerto company "
        "this Odoo company maps to. Leave empty with a company token.",
        copy=False,
    )
    l10n_pt_faturacerto_log_requests = fields.Boolean(
        string="Log API requests",
        help="Write FaturaCerto request and response details to the "
        "server log (Settings → Technical → Logs).",
        copy=False,
    )
    l10n_pt_faturacerto_pdf_iban = fields.Char(
        string="FaturaCerto PDF IBAN",
        help="IBAN printed for payment on issued FT and ND PDFs. "
        "Pushed to FaturaCerto with the Sync PDF Settings button; "
        "requires a white-label partner token and the FaturaCerto "
        "Company ID — with a company token, set it in the "
        "FaturaCerto portal instead.",
        copy=False,
    )
