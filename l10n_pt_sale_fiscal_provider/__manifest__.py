# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

{
    "name": "Portugal - Sales Fiscal Provider",
    "summary": "Provider-neutral issuance of Portuguese fiscal sales documents",
    "version": "20.0.1.0.0",
    "license": "LGPL-3",
    "maintainers": ["dreispt"],
    "development_status": "Beta",
    "author": "Daniel Reis, Odoo Community Association (OCA)",
    "category": "Sales/Sales",
    "website": "https://github.com/OCA/l10n-portugal",
    "depends": ["sale", "l10n_pt_account_fiscal_provider"],
    "data": [
        "security/ir.access.csv",
        "views/res_config_settings_views.xml",
        "views/sale_order_views.xml",
        "views/report_sale_order.xml",
        "wizard/l10n_pt_sale_fiscal_cancel_views.xml",
        "views/l10n_pt_fiscal_document_views.xml",
    ],
    "installable": True,
}
