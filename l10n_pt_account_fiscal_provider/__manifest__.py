# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

{
    "name": "Portugal - Account Fiscal Provider",
    "summary": "Provider-agnostic framework for Portuguese certified documents",
    "version": "20.0.1.0.0",
    "license": "LGPL-3",
    "maintainers": ["dreispt"],
    "development_status": "Beta",
    "author": "Daniel Reis, Odoo Community Association (OCA)",
    "category": "Accounting/Localizations/EDI",
    "website": "https://github.com/OCA/l10n-portugal",
    "depends": ["account", "account_debit_note", "l10n_pt_fiscal_document"],
    "data": [
        "security/ir.access.csv",
        "views/l10n_pt_fiscal_series_views.xml",
        "views/res_config_settings_view.xml",
        "views/account_journal_view.xml",
        "views/account_move_view.xml",
        "views/account_payment_view.xml",
        "views/l10n_pt_fiscal_document_views.xml",
        "views/l10n_pt_fiscal_provider_views.xml",
        "views/report_invoice.xml",
        "wizard/account_payment_register_view.xml",
        "wizard/l10n_pt_move_cancel_views.xml",
        "wizard/l10n_pt_payment_cancel_views.xml",
    ],
    "installable": True,
}
