# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, models


class L10nPtFiscalDocument(models.Model):
    _inherit = "l10n_pt.fiscal.document"

    @api.model
    def _select_related_ref_models(self):
        # Pickings are fiscal document sources: guias de transporte
        # issued for deliveries link back through ``related_ref``.
        return super()._select_related_ref_models() + [("stock.picking", "Transfer")]
