# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    l10n_pt_doc_line_id = fields.Integer(
        string="Legal Document Line ID",
        readonly=True,
        copy=False,
        help="Line identifier on the provider's legal document, stored "
        "at issuance. Providers use it for line-level references such "
        "as credit note rectification.",
    )
