On Delivery Orders and Internal Transfer documents, validating the
transfer automatically generates an InvoiceXpress "Guia de Transporte"
for the Done quantities.

Transport-specific settings live inside the picking's **Portugal
Fiscal Document** page: **Transport Doc. Validity** (the guia's
`due_date`, defaulting to the scheduled date + 7 days, editable before
issuance) and the InvoiceXpress group. Both ends of the transport need
a complete address — street, city, ZIP and country — or validation
fails with a clear error before any provider call.

Guia issuance and annulment follow the fiscal provider framework:
**New Legal Transport Document** issues an additional guia (each
issuance consumes a new document number), and every issued document
is annulled individually from its **Fiscal Documents** registry row —
fill in the cancellation reason there first, as InvoiceXpress requires
it.
