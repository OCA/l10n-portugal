# InvoiceXpress VAT exemption mapping — spec

**Status:** in progress
**Date:** 2026-11-20
**Scope:** `l10n_pt_account_invoicexpress` (AGPL-3, this repo).
**Related:** `l10n_pt_account_vat` (#198) and
`l10n_pt_account_fiscal_provider` (#206 stack) — dependencies at the
reviewed PR tips; `l10n_pt_vat` is not a dependency.

## Context

The Odoo 20 port of this addon targets the
`l10n_pt.fiscal.provider` adapter contract and the `l10n_pt_account_vat`
tax model. The legacy invoice-level exemption field is no longer a
dependency, so the document-level `tax_exemption` payload key must be
derived from the invoice lines' taxes instead.

## Spec

### Payload

- PT InvoiceXpress invoices use the actual invoice product lines
  plus section, subsection and note lines, which the API has no
  native type for: each non-empty text line is issued as a dedicated
  zero-price item (quantity 1, price 0) carrying the text in
  `description` (200-char cap) under the shared item name "Text",
  with the tax mirrored from the first product line — mirroring the
  FaturaCerto adapter. Credit and debit notes (NC/ND) carry product
  lines only.
- InvoiceXpress accepts one tax per item and one exemption reason per
  document. When the product lines carry zero-rate taxes that all
  share a single distinct exemption M-code, that code is sent once as
  `invoice.tax_exemption`; zero-rate lines sharing the code may
  coexist with taxable lines. Documents whose lines are all taxed
  omit the key entirely.
- Every issuance sends a deterministic `proprietary_uid`
  (`ODOO-<move id>`) as the provider idempotency key, so a repost
  after a mid-issuance failure resends the same key instead of
  minting a duplicate remote document.

### Validation

- Lines using different exemption codes are rejected with a
  `UserError` before any provider HTTP request is made for the
  document; the user must split the invoice.
- A zero-rate tax must have its exemption reason configured on the
  tax; there is no fallback to an unconfigured taxless item.
- A line with no tax, multiple taxes, or a tax group is rejected
  rather than silently reduced to the first tax.
- Reject any product line with a negative unit price or quantity
  before customer or tax synchronization, even if the document total
  is positive.
- The form shows the computed exemption as a read-only, non-stored
  field derived from the lines — never from the historical snapshot.
  Posted/archived invoices are not modified, and no journal defaults
  are copied onto taxes.

### Migration

- Upgrading must preserve old document IDs, links and types even when
  the target `l10n_pt_doc_*` column already exists — the dependency
  can initialize those columns before this module's pre-migrate runs,
  so existing values are copied into the new column instead of only
  renamed.
- Issued documents keep the InvoiceXpress document type they were sent
  with, remapped from the legacy `account_move.invoicexpress_doc_type`
  vocabulary to AT codes; existing drafts derive their type again so
  debit notes get `ND` instead of the journal's invoice type.
- Already-issued documents are registered in `l10n_pt.fiscal.document`
  with their remote id, number and provider preview link so the fiscal
  registry and PDF fallback keep working.
- Issued documents keep their provider-side document vocabulary
  in `account_move.invoicexpress_remote_doc_type`: VAT MOSS types
  collapse into `FT`/`NC` for the AT code but remote calls (settle,
  annulment) must keep hitting the `vat_moss_*` endpoints.
- Journals already configured for InvoiceXpress get the provider
  selected only when no provider is set — either by a real
  `invoicexpress_doc_type` or by owning issued documents, so a journal
  whose type was later cleared still keeps its provider link; already
  sent documents keep
  their provider document number, falling back to the original Odoo
  invoice name when missing.

### InvoiceXpress credentials

- The account name and API key live on the company and are edited in
  **Settings → Portugal Certified Invoicing → InvoiceXpress API**; the
  API key is restricted to accounting administrators. Each Odoo company
  maps to one InvoiceXpress account.
- Sales journals only pick the provider and the InvoiceXpress document
  type. Selecting the InvoiceXpress provider requires a real document
  type (not "none") plus company credentials in the same write, so a
  journal can never sit half-configured and post invoices without a
  legal document.
- Document, customer and tax API requests use the company's account
  name as the API subdomain and authenticate with the company's API key.
- Provider-side email sending is not part of the fiscal provider
  contract; documents are sent through Odoo's standard Send & Print,
  which uses the stored provider PDF.
- Provider availability requires the company's account name, API key,
  the journal's document type and a Portuguese company country;
  checking it never calls the API.
- On upgrade, former company-level settings keep their values on
  `res.company` — they are the same columns edited in Settings.
- The Settings connection test also verifies the company behind the API
  key: the v3 `api/v3/accounts` endpoint exposes the account's fiscal
  id, and a mismatch with the Odoo company VAT (normalized — country
  prefix and punctuation aside) downgrades the success to a warning,
  since documents would be certified under the wrong company. The
  account lookup is best-effort: a v2-only answer still reports the
  plain connection success.

### Receipt automation and contact detail sync

- Both behaviors are configured per company in **Settings → Portugal
  Certified Invoicing → InvoiceXpress API** and are enabled by default.
- When automatic receipts are disabled, inbound payments settling
  issued InvoiceXpress invoices still post and reconcile normally, but
  no RG receipt is requested from InvoiceXpress and the payment carries
  no fiscal document identity. Already-issued receipts are unaffected,
  and re-enabling the option does not backfill past payments.
- When contact detail sync is disabled, customer create/update payloads
  omit `email` and `phone` even when those fields are populated in Odoo;
  every other customer field still syncs. The option exists so databases
  with unclean contact data can avoid provider-side validation failures.
  When enabled, email and phone sync as before.

### Provider registration

- The adapter self-registers through the framework's
  `l10n_pt.fiscal.provider._register_provider("invoicexpress")`
  from its `post_init_hook` on install. On upgrade from Odoo 19.0, the
  `20.0.1.0.0` post-migration registers it before moving the legacy
  references and settings.
- Journals and documents reference the durable provider record; the
  framework record is retained when this adapter is uninstalled, so issued
  documents keep their provider identity and cached PDFs.
- The journal selector only offers providers whose adapter is installed;
  view conditions compare the related `invoicexpress_provider_code`
  (`l10n_pt_doc_provider_id.code`) instead of the old selection string.

### Debit notes

- Customer debit notes come from Odoo's standard Debit Note wizard on a
  posted invoice; the resulting `out_invoice` carries
  `debit_origin_id`, and the adapter reports the `ND` document type so
  documents post to `debit_notes.json` and finalize through the same
  change-state call.
- An original issued by the same InvoiceXpress account sends
  `invoice.owner_invoice_id` with the remote document ID; any other
  posted original sends `invoice.raw_owner_invoice` with the original
  document number or local name — never the wizard reference, which
  may include the reason text.
- A debit note whose original was issued by a different InvoiceXpress
  account is rejected before any provider request.
- Debit notes are only created for new documents; already-posted
  invoices are not remapped or reissued.

### Document PDF

- Issuance never downloads the PDF: the adapter declines the
  framework's post-invoice sync (`_fetch_pdf_on_post_invoice`), so posting adds
  no `api/pdf` round-trips.
- Printing an issued invoice asks InvoiceXpress for the
  certified PDF through `GET api/pdf/<document id>.json`, then downloads
  the signed URL in `output.pdfUrl`. A `202` (still generating), a
  missing or malformed payload, or an unverifiable URL surfaces the
  framework's retryable "PDF unavailable" error — never a substitute
  document.
- The download URL must use HTTPS without credentials on the default
  port; the host is not restricted because the provider may move the
  PDFs between services over time. It is fetched directly with
  redirects disabled and the API key is never forwarded. Only content
  starting with `%PDF-` is accepted.
- The first successful download is stored as the invoice's reference
  document; later prints reuse it without further provider requests.

### Draft previews

- Printing a draft invoice intercepts the standard Print action and
  serves the InvoiceXpress draft render (watermarked "ORIGINAL
  RASCUNHO", no fiscal sequence consumed) instead of the native
  report. The invoice is mirrored remotely as a draft: the first
  print creates it, later prints refresh it in place with a PUT —
  InvoiceXpress replaces the item list wholesale on update, so the
  full payload is resent and the remote draft always mirrors the
  current content.
- The remote draft id is tracked on `invoicexpress_draft_id` —
  deliberately not `l10n_pt_doc_id`, which means *issued* and drives
  the fiscal guards. Posting finalizes the draft in place
  (PUT-refresh, then `change-state` `finalized`): no second document
  is created, and the sequence/registry flow is unchanged. A draft
  deleted on the backend falls back to a fresh creation both at
  preview and at issuance time.
- Cancelling or deleting the Odoo draft deletes the remote draft
  through `change-state` `state: "deleted"` (the API has no DELETE);
  best-effort — a provider outage never blocks the local cancel or
  delete.
- Draft PDF generation is asynchronous like issuance, so the print
  retries the fetch briefly inside the action; a still-generating
  preview after the retries surfaces the retryable "try again"
  error, and unexpected failures fall back to the native draft
  report.
- Draft previews create no fiscal document registry rows: drafts
  are not numbered, are disposable, and the registry stays the audit
  trail of issued documents only.

### Transport failures

- Any request that never reaches a response — timeout, DNS, connection
  reset — surfaces as a retryable "Could not connect" user error
  instead of escaping as an internal server error. A repost is safe:
  the deterministic `proprietary_uid` keeps a retried issuance from
  minting a duplicate remote document.

### Document cancellation

- Cancelling an issued document calls `change-state.json` with
  `state: "canceled"` and a `message` reason — the cancel wizard's
  reason via context, or the generic "Anulado no Odoo" fallback;
  reasons over 50 characters are rejected before the provider call.
- A document already cancelled remotely counts as voided, so a
  retried batch cancel stays idempotent. Documents settled through
  the API cannot be cancelled (InvoiceXpress only allows that
  transition for invoice receipts); the provider error blocks the
  local cancel.
- Cancelling never re-downloads the PDF: annulment regenerates it
  asynchronously and the immediate fetch can only answer 202, so
  the adapter declines the framework's post-cancel refresh
  (`_fetch_pdf_on_cancel`) and the annulled copy is retrieved by
  Print on demand.

## Roadmap

- Consider mapping eligible negative discount lines to InvoiceXpress's
  fixed document discount. Only do so if the tax bases, VAT, currency
  rounding and document totals are unchanged.

## Non-goals

- Odoo 19 support, stock transport guides, or updating already-sent
  remote documents.

## Tasks

- [x] Spec the exemption derivation and validation rules.
- [x] Implement line-derived exemption code, payload key and
      pre-send validation.
- [x] Update view inheritance to the provider XMLIDs and show the
      computed exemption.
- [x] Update migration scripts for existing-column copies and
      provider backfill.
- [x] Extend tests: shared-code document payload, mixed-code
      rejection before HTTP, taxable-only omission.
- [x] Verify on a fresh disposable database: install + module tests,
      pre-commit.
- [x] Add company settings for automatic receipts and contact detail
      sync, both enabled by default.
- [x] Cover disabled receipt automation and omitted email/phone payloads
      with feature-level tests.
