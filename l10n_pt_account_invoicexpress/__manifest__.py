# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

{
    "name": "Portugal InvoiceXpress Integration",
    "summary": "Portuguese certified invoices using InvoiceXpress",
    "version": "20.0.1.0.0",
    "author": "Open Source Integrators, Odoo Community Association (OCA)",
    "license": "AGPL-3",
    "website": "https://github.com/OCA/l10n-portugal",
    "category": "Accounting/Localizations/EDI",
    "maintainers": ["dreispt"],
    "development_status": "Production/Stable",
    "depends": [
        "l10n_pt_account_vat",
        "l10n_pt_account_fiscal_provider",
        "account_debit_note",
    ],
    "data": [
        "views/account_journal_view.xml",
        "views/account_tax_view.xml",
        "views/account_move_view.xml",
        "views/res_config_settings_view.xml",
        "views/res_country_view.xml",
        "views/res_partner_view.xml",
        "data/res.country.csv",
    ],
    "images": ["static/description/cover.png"],
    "post_init_hook": "post_init_hook",
    "application": True,
    "installable": True,
}
