# Copyright (C) 2023 Open Source Integrators (<http://www.opensourceintegrators.com>)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models


class SaleOrder(models.Model):
    _inherit = "sale.order"

    def _create_invoices(self, final=False, grouped=False):
        moves = super()._create_invoices(final=final, grouped=grouped)
        moves_downp = moves.filtered(
            lambda move: move.invoice_line_ids.filtered(
                lambda line: line.is_downpayment and line.price_subtotal < 0
            )
        )
        for move in moves_downp:
            move._create_downpayment_credit_notes()
        return moves
