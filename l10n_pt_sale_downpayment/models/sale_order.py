# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models


class SaleOrder(models.Model):
    _inherit = "sale.order"

    def _create_invoices(self, final=False, grouped=False):
        moves = super()._create_invoices(final=final, grouped=grouped)
        # Invoices without deduction lines still need a pass: re-invoicing
        # after deleting the draft final invoice regenerates no lines but
        # must re-attach the orphaned advance payment credit notes.
        for move in moves.filtered(lambda move: move.move_type == "out_invoice"):
            move._create_downpayment_credit_notes()
        return moves
