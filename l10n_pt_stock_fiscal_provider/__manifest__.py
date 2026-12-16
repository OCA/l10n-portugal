# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

{
    "name": "Portugal - Stock Fiscal Provider",
    "summary": "Provider-agnostic framework for Portuguese certified "
    "transport documents on deliveries",
    "version": "20.0.1.1.0",
    "license": "LGPL-3",
    "maintainers": ["dreispt"],
    "development_status": "Beta",
    "author": "Daniel Reis, Odoo Community Association (OCA)",
    "category": "Inventory/Inventory",
    "website": "https://github.com/OCA/l10n-portugal",
    "depends": ["stock", "l10n_pt_account_fiscal_provider"],
    "data": [
        "data/ir_actions_server.xml",
        "views/stock_picking_type_view.xml",
        "views/stock_picking_view.xml",
    ],
    "installable": True,
}
