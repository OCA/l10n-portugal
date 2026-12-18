## Issue an invoice

1. Open the customer invoice and make sure it uses a sales journal
   configured for InvoiceXpress.
2. Check each product line has exactly one tax. A 0% tax needs its VAT
   exemption reason configured on the tax itself, and all zero-rated
   lines on the invoice must share a single exemption code — split
   invoices that mix different exemption reasons.
3. Confirm the invoice. Odoo posts it and InvoiceXpress issues and
   numbers the legal document; its number is used on the invoice.
4. The certified PDF is not downloaded at this point — printing the
   invoice fetches it on demand. If InvoiceXpress is still generating
   it, printing again later simply retries — do not repost the invoice.

InvoiceXpress does not accept negative unit prices or quantities. Use
a percentage discount on the affected line instead of a negative
discount line where appropriate.

The invoice form shows the provider details under **Portugal Fiscal
Document** and the computed VAT exemption under **InvoiceXpress**. The
**Fiscal Documents** smart button lists the registry entries and keeps
the provider-side preview link when one was stored.

## Preview a draft invoice

Printing a draft invoice on an InvoiceXpress journal downloads the
InvoiceXpress-rendered draft PDF instead of the Odoo layout, so you see
the actual certified layout — watermarked "ORIGINAL RASCUNHO" — before
posting. The first print creates the draft remotely; editing the
invoice and printing again refreshes it in place. If the preview is
still generating, retry in a moment.

Posting finalizes that same remote draft — no duplicate document is
created. Cancelling or deleting the draft invoice deletes the remote
draft as well, so previews never pile up in the InvoiceXpress backend.

Issued documents can also be annulled individually from their
**Fiscal Documents** registry row: fill in the row's **Cancellation
Reason** first — the same reason the cancel wizard collects — then
press **Cancel Legal Document**. This voids only that remote document;
cancelling the invoice or payment itself still voids every document
they issued.

## Print or backfill a certified PDF

To backfill a PDF, open a posted InvoiceXpress invoice migrated from
before Odoo 20 and choose **Print**. The invoice needs its original
InvoiceXpress document ID, and its journal must still point to the
InvoiceXpress account that issued it.

The certified PDF is fetched and cached on demand: printing accepts
only the verified provider document — it never reissues the invoice,
sends email, or falls back to an Odoo layout. There is no dedicated
bulk backfill action. If the PDF is unavailable, retry later or check
the company's InvoiceXpress credentials.

## Send an invoice

Use the standard Odoo **Send & Print** action: it mails the certified
InvoiceXpress PDF stored on the invoice. Posting never sends email
automatically.

## Credit notes and reporting

Credit notes linked to an InvoiceXpress invoice carry the original
document reference automatically. For a standalone credit note against
an invoice issued outside InvoiceXpress, fill **Reference** with the
full legal series/number (e.g. `FT A/1`) before posting.

To increase an issued amount, open the original customer invoice and
use Odoo's Debit Note action. Choose a sales journal connected to the
same InvoiceXpress account for InvoiceXpress-issued originals, enter
the adjustment lines, and confirm. InvoiceXpress issues an ND and keeps
the original document reference.

If you report these invoices via SAF-T, download the export from
InvoiceXpress.

## Live API test

`TestInvoiceXpressLive` is an opt-in smoke test that performs a real,
read-only `GET taxes.json` request against InvoiceXpress. It carries the
`-standard` tag, so the ordinary test suite never runs it, and it only
executes when all three environment variables are set — take them from
your secret store or shell, never hardcode them:

- `INVOICEXPRESS_ACCOUNT_NAME`
- `INVOICEXPRESS_API_KEY`
- `INVOICEXPRESS_COMPANY_VAT`

`INVOICEXPRESS_COMPANY_VAT` configures the VAT of the local Portuguese
test company; the `GET taxes.json` request does not send it and does not
verify the remote tax identity. If any variable is missing, the test
skips. Run it against a disposable installed Odoo 20 database with:

```
odoo-bin -d <test-database> -u l10n_pt_account_invoicexpress \
    --test-tags invoicexpress_live/l10n_pt_account_invoicexpress \
    --stop-after-init
```
