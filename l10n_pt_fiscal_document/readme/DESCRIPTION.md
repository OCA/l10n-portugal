This addon provides a registry for fiscal documents that legal document
providers report, such as invoices, payment receipts or transport
guides. It records what was issued, by which provider, its remote
identity, number, state, dates and amount, and links each entry back to
the Odoo document it was issued from.

It does not connect to any provider on its own: a provider addon, such
as `l10n_pt_account_faturacerto`, registers the documents it issues.
Open the **Fiscal Documents** menu under Invoicing to browse every
fiscal document registered by providers: filter by document kind,
provider, state or date.
