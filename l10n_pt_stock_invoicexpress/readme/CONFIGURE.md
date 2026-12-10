This feature depends on the InvoiceXpress Invoice generation feature.
See
<https://github.com/OCA/l10n-portugal/blob/20.0/l10n_pt_account_invoicexpress/README.rst>
for configuration details.

On Delivery Orders and Internal Transfer documents, validating the
transfer automatically generates an InvoiceXpress "Guia de Transporte"
for the Done quantities.

For VAT-exempt items, set the Tax Exemption Reason (PT) on the zero-rate
tax used by the sale line or delivery. InvoiceXpress accepts one reason per
transport document; deliver items with different reasons on separate guides.
