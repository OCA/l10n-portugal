Issue Portuguese certified invoices (FT, or FR invoice-receipts) and
credit notes (NC) through
[FaturaCerto](https://faturacerto.pt/), a cloud certified-invoicing API,
using the legal document provider framework.

Posting a customer invoice on a FaturaCerto-configured sales journal
emits the legal document through the REST API and stores its ID,
number and environment. Odoo prints and sends the official
FaturaCerto PDF, never a local substitute. Emission is safe to retry:
Odoo sends a stable `referencia_externa` that fingerprints the
document payload, so an identical retry replays the issued document
instead of duplicating it — reattempts should keep the document data,
series and company unchanged.

Products are synced to the FaturaCerto catalog automatically
(`artigos/obter-ou-criar` keyed on the Odoo internal reference),
identified customers are upserted by tax ID, series are resolved at
issuance time among the issuable ones (or pinned per
journal), and zero-percent Portuguese sales taxes can carry a VAT
exemption reason (`l10n_pt_account_vat`) so exempt lines are issued
with the proper legal reason.

Credit notes are issued as NC documents bound to the original invoice:
each line references the remote line it rectifies (validated against
`linhas-retificaveis`), a reason is required, and the credit-note
series is resolved like any other document.

The integration distinguishes the sandbox environment from
production, which is blocked on neutralized databases.
