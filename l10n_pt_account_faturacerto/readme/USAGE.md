**Issuing invoices**

1. Create a customer invoice on a sales journal configured for
   FaturaCerto. Supported documents are customer invoices
   (`out_invoice`), credit notes (`out_refund`) and debit notes
   (invoices linked through the *Debit Notes* module) in EUR or a
   foreign currency — `moeda` and `taxa_cambio` are sent
   automatically — whose lines
   have a single mainland Portuguese VAT rule each: a fiscal-space
   rate (23/22/16/13/12/9/6/4%) or a zero-percent sales tax with a
   **FaturaCerto VAT Exemption Code** configured on the tax form.
   Sections and notes are skipped; any other line type or missing tax
   is rejected before posting.
2. Optionally sync the document series first (**Sync Document
   Series** in the FaturaCerto settings block, or **Invoicing →
   Configuration → Portugal Document Series → Sync**) so the pickers
   list the series FaturaCerto knows about; issuability (active,
   communicated in production, not closed) is verified against the
   live API at issuance. The draft's
   **Document Type** is derived from the Odoo document (invoice → FT,
   credit note → NC, debit note → ND) and shown read-only; pick an
   **FR** series on the
   draft to issue an invoice-receipt instead — FR is the
   paid-at-issuance alternative to FT. Pick the **Document Series** on
   the draft when the journal
   default is not the right one — leaving it empty uses the journal's
   pinned series for that document family, or the newest issuable one
   resolved at issuance.
   Confirm the invoice. Odoo upserts the
   customer when it has a valid tax ID, creates or fetches the catalog
   article for each line, then emits the document. The FaturaCerto ID
   and legal number (`numero_completo`) are stored on the invoice and
   cannot be edited by hand — only the issuance flow writes them; the
   issuing environment is snapshotted on the fiscal document registry
   row.
3. Use **Print** to get the official FaturaCerto
   PDF, which Odoo caches on the invoice. If the PDF cannot be fetched,
   the issued document is kept and printing can be retried later.
4. **Send & Print** uses Odoo's standard mail flow.

**Issuing credit notes**

1. Reverse a posted invoice that was issued through FaturaCerto (for
   example with the standard *Reverse* wizard). The wizard copies its
   reason into the credit note's *Reference*; a reason of up to 50
   characters is required — leaving the wizard's reason empty keeps
   the default reference, which is rejected at posting — and is sent
   as the NC `motivo`.
2. Each credit line must match exactly one product line of the
   original invoice (by product, or by description for lines without
   one). Before posting, Odoo reads the original document's
   `linhas-retificaveis` and rejects lines that would credit more
   than the remaining quantity or that point to a non-rectifiable
   remote line.
3. Confirm the credit note. Odoo emits an NC on the NC series with
   `documento_referenciado_id` set to the original document and each
   line carrying `linha_referenciada_id`. Partial credits are
   supported as long as the cumulative credited quantity stays within
   the original line.

**Issuing debit notes**

1. On a posted invoice that was issued through FaturaCerto, use
   *Add Debit Note* (from the `account_debit_note` module, installed
   as a dependency). The wizard copies its reason into the debit
   note's *Reference*; a reason of up to 50 characters is required —
   leaving the wizard's reason empty keeps the default reference,
   which is rejected at posting — and is sent as the ND `motivo`.
2. Debit note lines follow the same matching rules as credit notes:
   each must match a product line of the original invoice and
   carries `linha_referenciada_id`. Unlike credit notes, quantities
   are not capped by the original line — a debit note adds a charge.
3. Confirm the debit note. Odoo emits an ND on the ND series with
   `documento_referenciado_id` set to the original invoice. Debit
   notes can only reference invoices — a debit note created on a
   credit note is rejected before posting.

**Cancelling documents**

Cancelling a posted invoice, credit note, debit note or payment first
annuls the FaturaCerto document (invoices and notes through
`POST /documentos/{id}/anular`, payment receipts through
`POST /recibos/{id}/anular`). If FaturaCerto refuses — for
example because the document is already paid or has been rectified —
the cancellation is blocked and the invoice stays posted; settle or
rectify it in FaturaCerto first. A document already annulled remotely
counts as done, so retrying a cancelled batch is safe.

**Payment receipts (RG)**

1. Register a payment against posted invoices that were issued through
   FaturaCerto (for example with **Payments → Customer Payments** or
   the invoice's *Pay* button). Once the payment is reconciled, Odoo
   issues an RG receipt on an RG series — the invoice journal's
   *Receipt Series* pin when set, otherwise the newest issuable RG
   series — for the amounts actually applied, so partial payments
   receipt only what was paid.
2. A payment settling several invoices at once (the register wizard's
   *Group Payments* option) issues a single receipt listing every
   settled document; this needs the `recibo_varias_faturas` option
   enabled on the FaturaCerto company.
3. The receipt number and ID are stored on the payment and its PDF is
   fetched from FaturaCerto; **Print** on the payment serves the
   certified copy. Analysing > Reporting or the fiscal document
   registry lists it under *Receipt*.
4. Cancelling the payment annuls the remote receipt first; if
   FaturaCerto refuses (for example because the receipt is already
   settled), the cancellation is blocked. A receipt is issued once per
   payment — invoices reconciled to it afterwards are not
   auto-receipted.

**Retrying and reconciling**

Emission sends a `referencia_externa` derived from the database,
invoice and payload. Retrying an unchanged invoice replays the same
document (HTTP 200) instead of duplicating it; changing the invoice
data produces a new reference, so a previous remote document is never
silently adopted — reconcile it in FaturaCerto first. If FaturaCerto
cannot be reached during emission, check the provider before posting
again: the document may already exist remotely.
