# Provider invoice PDF — spec

**Status:** in progress **Date:** 2026-11-21 **Scope:** `l10n_pt_invoice_provider` —
`account.move` invoice PDF rendering and Send & Print paths. **Related:** —

## Context

Customer invoices issued through a legal document provider (InvoiceXpress and future
providers) already have an official PDF that the provider manages. Letting Odoo render
its own PDF for those moves would produce a non-official copy that could be printed or
sent to the customer. Portuguese customer invoices without any provider still need a
printable document, but it is not a fiscal document, so it must be labeled as a
proforma.

## Spec

### Provider-backed documents never get an Odoo PDF

- Applies to posted `out_invoice` and `out_refund` moves that have
  `l10n_pt_doc_provider_id` set or `l10n_pt_doc_id` set — that is, moves assigned to a
  legal provider or already linked to an issued document.
- Covers both entry points:
  - direct report Print (`ir.actions.report`, `account.account_invoices`);
  - Send & Print (`account.move.send._generate_and_send_invoices`), including the
    proforma fallback path.
- Only a PDF fetched from the provider and linked as the move's official document may be
  used. PDFs that Odoo generated earlier for the move are not trusted.
- The core `invoice_pdf_report_file` field is the only PDF link, and for issued
  documents it holds exclusively the provider PDF: provider and document type are
  frozen at issuance, so no other path can write a different PDF there.
- PDF retrieval happens only at issuance (best-effort, inside `_post`) and on
  demand through View Document, which fetches by `l10n_pt_doc_id` via the
  provider's `get_document_pdf` and stores the result. Every other consumer —
  Print, Send & Print, portal and direct download — reads the stored file and
  never calls the provider API.
- A provider move without `l10n_pt_doc_id` blocks before any fetch or issuance — there
  is no remote document to fetch.
- A missing stored PDF is a retryable error on Print and download paths: no local
  rendering, no proforma fallback for that move. Issuance that already completed
  is not rolled back. Send & Print instead emails the provider permalink in the
  message body when one is available; without a permalink it reports the same
  retryable error.
- Draft moves and moves without a provider keep standard Odoo behavior.

### Portuguese invoices without provider render as proforma

- A posted `out_invoice` on a Portuguese journal (fiscal country PT) with no provider
  assigned or configured and no `l10n_pt_doc_id` renders through the native Odoo report
  with the proforma title.
- Excluded from this rule: non-PT journals, drafts, credit notes (`out_refund`) and any
  provider-backed move. Those keep the standard titles. Provider-backed moves are never
  labeled proforma.

### Eager fetch at posting

- Posting may attempt the provider PDF fetch right after document issuance, but a
  missing or unavailable PDF must not roll back the successfully issued legal document.

### Settlement is a post-commit side effect

- `payment_state` is a stored computed field whose transitions never pass through
  `write()`, so the paid transition is detected inside `_compute_payment_state`.
- `settle_document` runs through Odoo's `after_commit` helper in a fresh cursor:
  the provider is only notified once the payment actually persisted, and provider
  errors are logged instead of raised. Recomputes can replay the call, so
  implementations must be idempotent.

### Posting a batch is all-or-nothing locally

- `_post` validates every due move before calling `super()._post()`: journal
  provider match, adapter presence and document type are all pre-flight
  checks, so configuration errors reject the batch before anything posts or
  any remote document is issued.
- Document issuance then runs per posted move inside the same transaction.
  A provider failure on any move rolls back the whole batch — moves return to
  draft — while remote documents already issued stay issued. `create_document`
  must therefore be idempotent so a repost links the existing remote document
  instead of duplicating it.

### Provider defaults are a creation-time snapshot

- New sale documents copy the journal's provider (including none) and document type
  when they are created. Values passed explicitly or through context defaults win.
  Posted and cancelled documents keep their stored values; journal edits never
  rewrite them.
- Changing a journal's provider refreshes the provider and type of unissued draft
  invoices and credit notes on that journal whose provider differs. Drafts that
  already match, posted documents and issued documents are untouched. Other journal
  edits do not refresh document defaults.

### Posting requires the journal's provider

- A draft customer invoice or credit note whose stored `l10n_pt_doc_provider_id`
  (including none) differs from its journal's configured provider cannot be
  posted. The check runs before posting and before any provider request, so a
  mismatched move never reaches document issuance.
- Soft posting may still queue future-dated moves; the check applies when a move
  is actually due, not when it is scheduled.

### Provider registry records

- Provider identity is a durable `l10n_pt.invoice.provider.record` row with an
  immutable stable code and a stable database ID. Journals and documents
  reference the record; the code remains the adapter identity used for provider
  lookups.
- A journal may only select an installed implementation: the selector lists
  only active records, and records cannot be created or opened manually. The
  record's `active` flag is synced from the loaded adapters on every registry
  load, so uninstalled adapters leave an archived record behind.
- Historical records survive adapter uninstallation. Issued documents keep
  printing their cached provider PDF without errors even when the adapter is
  gone; only an uncached PDF fetch reports the missing adapter.
- Posting a draft sale document that still references a removed adapter is
  blocked before issuance and before any external provider request.
- This is the first 20.0 release of the framework; there is no migration from
  the unreleased selection-based prototype.

### Legal document download resolves the provider PDF

- `_get_invoice_legal_documents_all` (portal download) and
  `_get_invoice_legal_documents("pdf")` (direct download) return the stored
  provider PDF for provider-backed moves, then delegate to `super()` so extra
  formats are preserved. They never fetch: a missing stored PDF raises the
  retryable "has not been retrieved" error pointing to View Document — there
  is no provider fallback to a local render.

### View Document prefers the PDF, falls back to the link

- `action_l10n_pt_view_document` tries the stored PDF first, fetching it from
  the provider on demand when missing (the backfill path for documents whose
  Confirm-time fetch failed). Only when the PDF cannot be produced does it open
  the provider permalink; with neither, it falls back to any stored invoice PDF.

### Cancelling voids the provider document

- `button_cancel` on an issued document calls the provider's
  `cancel_document` before the local cancel; the remote document must be voided
  first because a cancelled move can never be reconfirmed. A provider refusal
  or a missing adapter blocks the whole cancel — nothing changes locally.
- The contract default refuses cancellation, so providers that cannot void
  documents block local cancels rather than orphaning the remote document.
- Batch cancels resolve every provider before any remote call, and reject
  already-cancelled moves up front, so a late failure cannot leave earlier
  documents voided while the batch is rejected. `cancel_document` must be
  idempotent so a retry after a mid-batch provider failure converges.
- Cancelled documents keep their `l10n_pt_doc_*` identity and cannot return to
  draft; corrections go through credit notes.

### Provider boundary

- The InvoiceXpress adapter (#200 work) supplies `get_document_pdf` and remains
  unchanged. This spec defines framework behavior only.

## Decisions

- 2026-11-21: Provider and document type are snapshotted at creation instead of being
  recomputed from the journal while drafting (supersedes the earlier draft-recompute
  design). Journal provider changes explicitly refresh only unissued drafts, so
  posted and issued documents always keep the values they were created with.
- 2026-11-22: Provider identity moves from a transient selection string to durable
  `l10n_pt.invoice.provider.record` rows so history survives adapter uninstallation.

## Non-goals

- Changes to provider adapters or to the document issuance flow.

## Tasks

- [x] Write this spec
- [x] Add regression tests (`tests/test_provider_invoice_pdf.py`)
- [x] Implement provider PDF policy and PT proforma rule
- [x] Green round on `l10n-pt-provider-pdf-verify`
