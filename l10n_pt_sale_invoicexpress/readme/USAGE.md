The fiscal document type follows the report being printed: the quotation
report issues an OR on a draft or sent quotation and, because InvoiceXpress
has no order-note endpoint, an OR on a confirmed order as well; the
pro-forma report issues a PF. Printing issues the document when none exists
and reuses it while the order is unchanged. Confirming or emailing a sale
does not issue one, and the fiscal tab's Issue button always publishes a
new version explicitly.

The order must be in EUR. Each product line must have a positive quantity,
a nonnegative price, a discount from 0 to 100%, and one percentage VAT rate.
All zero-rated lines must specify the same VAT exemption reason. The customer
comes from the invoice address. Odoo uses a client code for that address
and verifies the client's fiscal ID, or name if there is no fiscal ID.
It does not select an InvoiceXpress client by name alone. Sections and
notes are not sent as items.

Odoo checks the InvoiceXpress draft total against the order total at EUR
precision before finalizing. If the total is missing, invalid, or different,
Odoo reports the draft ID and leaves it unfinalized. Review that draft
in InvoiceXpress before issuing again.

Open the issued document from Fiscal Documents. If the fiscal PDF is still
being generated, use **Retry Fiscal PDF** later or open the InvoiceXpress
preview link when one is available. Odoo does not use the ordinary quotation
as a substitute. To annul a fiscal document, select it and enter a reason;
this does not cancel the sale.

If Odoo cannot confirm issuance, check the reference or the known document ID
from the error in the original InvoiceXpress account **before issuing again**.
Odoo does not retry automatically: reconcile the estimate in InvoiceXpress
manually, then issue again only after confirming that no matching estimate
already exists. The reference identifies the attempt for this reconciliation;
it is not an idempotency key.
