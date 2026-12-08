# Stock Fiscal Provider

Provider-agnostic framework for Portuguese certified transport
documents (guias de transporte) issued on deliveries, mirroring the
account-side `l10n_pt_account_fiscal_provider` bridge for stock.

Operation types (`stock.picking.type`) play the same role journals
play for invoices: they hold the legal document provider, the AT
document type (GT/GR/GA/GC/GD) and a default fiscal series. Pickings
(`stock.picking`) snapshot that configuration at creation and issue
the legal document when they are validated; cancelling a picking with
an issued document voids it remotely first, and pickings linked to
fiscal documents cannot be deleted.
