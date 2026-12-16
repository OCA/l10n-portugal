# Usage

Open the **Fiscal Documents** menu under Invoicing to browse every
fiscal document registered by providers: filter by document kind
(invoice, receipt, transport, commercial), provider, state or date,
and open a record to see its amounts, settlement details, cached PDF
and the raw provider payload.

The smart button on an invoice or payment lists the fiscal documents
that reference it.

To annul a single document, open its registry row, fill in
**Cancellation Reason** (sent to the provider; a generic reason is
used when left empty) and press **Cancel Legal Document**. Only that
remote document is voided on the provider — sibling documents issued from the same source stay
valid — and the row is marked cancelled with the reason kept for
audit. Providers that cannot void individual documents refuse with an
error instead of orphaning the remote document.
