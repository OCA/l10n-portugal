# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

{
    "name": "Portugal - FaturaCerto Invoicing",
    "summary": "Portuguese certified invoices issued through FaturaCerto",
    "version": "20.0.1.0.0",
    "license": "LGPL-3",
    "author": "Daniel Reis, Odoo Community Association (OCA)",
    "category": "Accounting/Localizations/EDI",
    "website": "https://github.com/OCA/l10n-portugal",
    "depends": [
        "l10n_pt_account_fiscal_provider",
        "l10n_pt",
        "l10n_pt_account_vat",
        "l10n_pt_fiscal_document",
    ],
    "data": [
        "views/account_move_view.xml",
        "views/res_company_view.xml",
        "views/res_config_settings_view.xml",
        "views/res_partner_view.xml",
    ],
    "post_init_hook": "post_init_hook",
    "maintainers": ["dreispt"],
    "development_status": "Alpha",
    "installable": True,
}
