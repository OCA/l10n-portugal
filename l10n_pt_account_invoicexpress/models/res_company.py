# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    invoicexpress_account_name = fields.Char(string="InvoiceXpress Account Name")
    invoicexpress_api_key = fields.Char(
        string="InvoiceXpress API Key",
        groups="account.group_account_manager",
        copy=False,
    )
    invoicexpress_auto_receipt = fields.Boolean(
        string="Automatic InvoiceXpress Receipts",
        default=True,
        help="Automatically issue InvoiceXpress receipts when inbound payments "
        "reconcile issued invoices.",
    )
    invoicexpress_sync_contact_details = fields.Boolean(
        string="Sync InvoiceXpress Contact Details",
        default=True,
        help="Send the customer email and phone number when syncing contacts "
        "to InvoiceXpress.",
    )
