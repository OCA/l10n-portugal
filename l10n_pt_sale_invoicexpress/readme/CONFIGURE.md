1. Configure the InvoiceXpress account name and API key for the Portuguese
   fiscal company.
2. Select InvoiceXpress as the company's sales fiscal provider.
3. Make sure the VAT names on the order correspond to taxes with the same
   rates in InvoiceXpress. The estimate API selects taxes by name.

Estimates use the default InvoiceXpress sequence for their document type.
Sales cannot choose a sequence per document or synchronize fiscal series
with this addon.

Odoo records the issuing InvoiceXpress account on each new Sales fiscal
document. If you switch accounts, configure the original account before
annulling one of its documents or requesting its PDF again. Odoo cannot
perform these operations on documents whose issuing account is unknown.
