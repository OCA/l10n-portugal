# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Applied downpayments generate a Credit Note",
    "version": "18.0.1.0.0",
    "license": "AGPL-3",
    "author": "Daniel Reis, Odoo Community Association (OCA)",
    "summary": "Credit the original down payment invoice "
    "and avoid negative invoice lines",
    "website": "https://github.com/OCA/l10n-portugal",
    "category": "Accounting/Localizations/EDI",
    "maintainers": ["dreispt"],
    "development_status": "Beta",
    "depends": ["sale"],
    "data": [
        "security/ir.model.access.csv",
        "wizard/l10n_pt_advance_payment_confirm_views.xml",
        "views/account_move_views.xml",
    ],
    "auto_install": False,
    "installable": True,
}
