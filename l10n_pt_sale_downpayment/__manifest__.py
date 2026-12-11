# Copyright (C) 2021 Open Source Integrators (<http://www.opensourceintegrators.com>)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Applied downpayments generate a Credit Note",
    "version": "20.0.1.0.0",
    "license": "AGPL-3",
    "author": "Open Source Integrators, Odoo Community Association (OCA)",
    "summary": "Credit the original down payment invoice "
    "and avoid negative invoice lines",
    "website": "https://github.com/OCA/l10n-portugal",
    "category": "Accounting/Localizations/EDI",
    "maintainers": ["dreispt"],
    "development_status": "Beta",
    "depends": ["sale"],
    "data": [
        "security/ir.access.csv",
        "wizard/l10n_pt_advance_payment_confirm_views.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "l10n_pt_sale_downpayment/static/src/components/actionable_errors/*",
        ],
    },
    "auto_install": False,
    "installable": True,
}
