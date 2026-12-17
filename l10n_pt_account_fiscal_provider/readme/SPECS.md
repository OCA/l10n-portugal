# Provider invoice PDF — spec

**Status:** in progress
**Date:** 2026-11-21
**Scope:** `l10n_pt_account_fiscal_provider` —
`account.move` invoice PDF rendering and Send & Print paths.
**Related:** `readme/SPECS-document-series.md` (series selection
contract), `docs/L10N_PT_INVOICE_API.md` (provider survey)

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
- For issued documents the stored PDF lives in one of two slots: the move's
  `invoice_pdf_report_file` attachment or the fiscal document registry row's
  `pdf_attachment_id` (both point at the same `ir.attachment` — adapters link,
  never duplicate). Provider and document type are frozen at issuance, so no
  other path can write a different PDF there.
- PDF retrieval happens at issuance (best-effort, inside `_post`) and on
  demand through the Print action, which fetches by
  `l10n_pt_doc_id` via the provider's `_get_fiscal_document_pdf` and store
  the result. Every other consumer — Send & Print, portal and direct
  download, and the report stream itself — reads the stored file and never
  calls the provider API.
- A provider move without `l10n_pt_doc_id` blocks before any fetch or issuance — there
  is no remote document to fetch.
- A missing stored PDF is a retryable error on download and Send &
  Print paths. Direct Print degrades gracefully instead: the QWeb report
  renders with `l10n_pt_pdf_uncertified` set and a visible
  "NON-CERTIFIED DOCUMENT" banner, so an uncertified copy can never be
  mistaken for the fiscal document. Issuance that already completed is
  not rolled back; Send & Print logs the error on the invoice chatter
  and skips it instead of failing the batch.
- Moves without a provider keep standard Odoo behavior.
- Draft moves of provider documents print the provider-rendered
  preview when the adapter implements the optional
  `_get_draft_document_pdf` hook: the print action downloads the
  returned bytes instead of the native draft report. The hook
  receives bytes-or-None semantics — None or an unexpected failure
  falls back to the native render, while a UserError (the preview is
  still generating) propagates so the user retries rather than
  printing the wrong document. The preview is stored in a single
  reused `draft-preview.pdf` attachment overwritten on each print.
  Draft previews create no fiscal document registry rows: the
  registry stays the audit trail of issued documents.

### Where the stored PDF lives (core mechanism)

Core has no real `invoice_pdf_report_file` column. It is a
`fields.Binary(attachment=True)`, so the ORM stores the bytes in an
`ir.attachment` row keyed by `(res_model='account.move', res_id=<move>,
res_field='invoice_pdf_report_file')`. `invoice_pdf_report_id` is a computed,
non-stored `Many2one('ir.attachment')` that re-finds that row through
`_compute_linked_attachment_id` — a direct Many2one would expose every
attachment on the move to the user, this way only the PDF-field attachment
resolves.

- Core writes the slot only in `account.move.send._link_invoice_documents`,
  during Send & Print. Plain Print never populates it.
- Core consumers of the slot: `_get_invoice_legal_documents[_all]` (portal
  and direct download), `is_move_sent`/`highlight_send_button`, and
  `_detach_attachments`, which deletes the attachment when the move resets to
  draft so the PDF regenerates. `ir.attachment.unlink` detaches
  (`res_field = False`, renamed) instead of deleting under
  `restrictive_audit_trail` companies.
- This module reuses the same triple in `_l10n_pt_ensure_document_pdf`, so
  the provider PDF becomes "the" invoice PDF for every core consumer with no
  extra wiring. The fiscal document registry row's `pdf_attachment_id` links
  the same attachment for sources that are not `account.move` (payments) and
  for audit.
- `_l10n_pt_report_pdf_attachment` is the single resolution point for report
  streams: `account.move` prefers `invoice_pdf_report_id`, other mixin models
  fall back to the latest done registry row's `pdf_attachment_id`. Records
  with no stored PDF fall through to the normal QWeb render marked
  `l10n_pt_pdf_uncertified`.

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

### Posting a batch is all-or-nothing locally

- `_post` validates every due move before calling `super()._post()`: journal
  provider match, adapter presence, document type and the provider's
  `_check_document_before_issue` hook are all pre-flight checks, so
  configuration errors reject the batch before anything posts or any
  remote document is issued. The hook defaults to a no-op; providers
  override it (with the usual `self.code` guard) to reject documents
  their API cannot issue — it runs again inside
  `_create_fiscal_document`, so both paths enforce the same rules.
- Document issuance then runs per posted move inside the same transaction.
  A provider failure on any move rolls back the whole batch — moves return to
  draft — while remote documents already issued stay issued. `_create_fiscal_document`
  must therefore be idempotent so a repost links the existing remote document
  instead of duplicating it.
- After a successful issuance the move's `name` becomes the provider's legal
  document number (e.g. `FT FT2026A/1`). The rename is skipped for
  hash-chained moves (`inalterable_hash` set) and when another posted move in
  the same journal already uses the number; a `UserError` during the rename is
  logged and never rolls back the issued document. Issued documents are
  excluded from `_get_last_sequence_domain` so legal numbers cannot feed the
  journal sequence computation.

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
- Confirming a document that will be issued on a series-capable provider
  requires `l10n_pt_doc_series_id` to be filled; the journal pin only
  prefills the draft default. The check runs in `_post` before any remote
  call, alongside the other pre-issuance validations.
- A payment that liquidates issued fiscal documents likewise requires a
  Receipt Series pick before its receipt is issued; the check runs in the
  partial-reconcile hook and rolls the payment posting back with it.
- Providers may opt out of automatic receipt creation per fiscal journal
  through `_auto_create_payment_receipts(journal)`. Payment posting and
  reconciliation then skip receipt creation and the Receipt Series
  requirement, while explicit `l10n_pt_create_document()` calls remain
  available.
- Soft posting may still queue future-dated moves; the check applies when a move
  is actually due, not when it is scheduled.

### Provider registry records

- Provider identity is a durable `l10n_pt.fiscal.provider` row with an
  immutable stable code and a stable database ID. Journals and documents
  reference the record; the code doubles as the adapter discriminator —
  each adapter declares it through `selection_add` on `code` and
  overrides the contract methods guarded by `self.code` (the
  `payment.provider`/`delivery.carrier` pattern).
- A journal may only select an installed implementation: the selector lists
  only active records, and records cannot be created or opened manually. The
  record's `active` flag is synced from the loaded adapters on every registry
  load and by the selection `ondelete` policy at uninstallation, so
  uninstalled adapters leave an archived record behind.
- Historical records survive adapter uninstallation. Issued documents keep
  printing their cached provider PDF without errors even when the adapter is
  gone; without a cached PDF, Print renders the marked uncertified copy.
- Posting a draft sale document that still references a removed adapter is
  blocked before issuance and before any external provider request.
- This is the first 20.0 release of the framework; there is no migration from
  the unreleased selection-based prototype.

### Legal document download resolves the provider PDF

- `_get_invoice_legal_documents_all` (portal download) and
  `_get_invoice_legal_documents("pdf")` (direct download) return the stored
  provider PDF for provider-backed moves, then delegate to `super()` so extra
  formats are preserved. They never fetch: a missing stored PDF raises the
  retryable "has not been retrieved" error pointing to Print — there
  is no provider fallback to a local render.

### Cancelling voids the provider document

- `button_cancel` on an issued document calls the provider's
  `_cancel_fiscal_document` before the local cancel; the remote document must be voided
  first because a cancelled move can never be reconfirmed. A provider refusal
  or a missing adapter blocks the whole cancel — nothing changes locally.
- The contract default refuses cancellation, so providers that cannot void
  documents block local cancels rather than orphaning the remote document.
- Batch cancels resolve every provider before any remote call, and reject
  already-cancelled moves up front, so a late failure cannot leave earlier
  documents voided while the batch is rejected. `_cancel_fiscal_document` must be
  idempotent so a retry after a mid-batch provider failure converges.
- Cancelled documents keep their `l10n_pt_doc_*` identity and cannot return to
  draft; corrections go through credit notes.
- The move form shows a Cancel button on posted moves with `l10n_pt_doc_id`
  (draft moves keep the core one); it opens the `l10n_pt.move.cancel`
  wizard, which collects the annulment reason and forwards it through the
  `l10n_pt_doc_cancel_reason` context key to `button_cancel` and the
  provider's `_cancel_fiscal_document`. Providers that need a reason read
  it from the context; callers outside the wizard get no key.
- Once the provider confirms the annulment, the document records the audit
  trail — `l10n_pt_doc_cancel_reason` (the wizard reason when supplied),
  `l10n_pt_doc_cancelled_by` and `l10n_pt_doc_cancelled_date` — shown on the
  invoice form's Portugal Fiscal Document tab. The same fields exist on
  `account.payment` for receipt voids.
- After a confirmed annulment the stored provider PDF is re-downloaded
  (`_l10n_pt_refresh_fiscal_document_pdf`, best-effort) so the certified
  copy shows the cancelled state instead of the pre-annulment render.
  Providers that regenerate the annulled PDF asynchronously — the
  immediate fetch can only fail — opt out through the
  `_fetch_pdf_on_cancel` hook and leave retrieval to the Print action.

### Provider boundary

- The InvoiceXpress adapter (#200 work) supplies `_get_fiscal_document_pdf` and remains
  unchanged. This spec defines framework behavior only.

## Decisions

- 2026-11-21: Provider and document type are snapshotted at creation instead of being
  recomputed from the journal while drafting (supersedes the earlier draft-recompute
  design). Journal provider changes explicitly refresh only unissued drafts, so
  posted and issued documents always keep the values they were created with.
- 2026-11-22: Provider identity moves from a transient selection string to durable
  `l10n_pt.fiscal.provider` rows so history survives adapter uninstallation.

## Non-goals

- Changes to provider adapters or to the document issuance flow.

## Tasks

- [x] Write this spec
- [x] Add regression tests (`tests/test_provider_invoice_pdf.py`)
- [x] Implement provider PDF policy and PT proforma rule
- [x] Green round on `l10n-pt-provider-pdf-verify`
