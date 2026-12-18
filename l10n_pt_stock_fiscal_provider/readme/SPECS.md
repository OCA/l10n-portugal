# Stock fiscal provider — spec

**Status:** draft
**Date:** 2026-12-08
**Scope:** `l10n_pt_stock_fiscal_provider` — stock bridge of the
fiscal provider framework.
**Related:** `l10n_pt_fiscal_document/readme/SPECS.md` (module layout
and trigger model), `l10n_pt_account_fiscal_provider/readme/SPECS.md`
(account bridge this mirrors), InvoiceXpress prior art
(`l10n_pt_transport_provider`, `l10n_pt_stock_invoicexpress` in
`l10n-portugal-mig-stock`).

## Context

The registry spec reserves this module as the stock bridge: guias de
transporte (GT/GR/GA) cover a `stock.picking` delivery, one picking
can produce several documents, and issuance hangs on user-confirmed
points (confirm OR (re)print). The InvoiceXpress-era modules already
proved the shape: the operation type carried the provider and the
document kind (`invoicexpress_doc_type`: transport/shipping), the
picking snapshotted it, and `button_validate` issued the document.

## Spec

### Operation type is the fiscal configuration record

- `stock.picking.type` carries `l10n_pt_doc_provider_id` (provider
  registry Many2one), `l10n_pt_doc_type` (AT transport code:
  GT/GR/GA/GC/GD) and `l10n_pt_doc_series_id` (single series pin).
  Provider and document type must be set together; providers are
  rejected on non-PT companies — the journal counterparts of the
  account bridge.
- Unlike a journal (which serves many document families), an
  operation type issues one kind of transport document, so a single
  series pin suffices. `_l10n_pt_doc_series(doc_type)` resolves it
  with the same rules as the journal slots: provider, company and
  `doc_type` must all match; untyped series cannot be pinned.
- `l10n_pt_doc_enabled` mirrors the journal compute: provider code
  installed and `provider._is_available(picking_type)` — the contract
  receives the operation type as the configuration record.

### Picking snapshots and issues

- `stock.picking` mixes in `l10n_pt.fiscal.provider.mixin` with
  snapshot semantics identical to `account.move`: provider and
  `l10n_pt_doc_type` are copied from the operation type at creation
  (explicit values and context defaults win) and re-derived only for
  unissued drafts.
- `_l10n_pt_fiscal_series_source` returns the picking type, so
  `_l10n_pt_doc_series_for` resolves document pick → operation-type
  pin with the shared precedence.
- `button_validate` runs the same pre-flight as `account.move._post`
  (provider match, installed adapter, document type, required series,
  `_check_document_before_issue`) before any stock move is processed,
  then issues `l10n_pt_create_document()` per validated picking and
  syncs the provider PDF best-effort. A provider failure rolls back
  the whole validation; issuance idempotency is a provider contract
  requirement.
- `action_cancel` resolves every provider upfront, calls
  `_cancel_fiscal_document` per issued document, stores the cancel
  audit and refreshes the PDF — remote-first ordering identical to
  `account.move.button_cancel`. Pickings already `done` are refused
  before any remote call: stock cannot cancel a validated transfer,
  so voiding its documents must not run ahead of a local cancel that
  is guaranteed to fail.
- `action_l10n_pt_issue_document` issues an additional document on a
  validated picking — the "one picking, several guias" path. It runs
  the same pre-flight as `button_validate` plus the provider's
  `_check_document_before_issue`.
- `action_l10n_pt_cancel_documents` voids every issued document
  through the provider without touching picking state — the only
  void path for validated deliveries.
- `unlink` refuses pickings with linked fiscal documents.
- The provider PDF lives on the registry row's `pdf_attachment_id`
  (pickings have no `invoice_pdf_report_file` slot); consumers read
  the stored copy through the mixin's report hooks.

### Framework hooks added

- `l10n_pt.fiscal.provider.mixin._l10n_pt_fiscal_series_source` —
  defaults to `_l10n_pt_fiscal_journal()`; the stock bridge overrides
  it with the operation type.
- `l10n_pt.fiscal.series._l10n_pt_series_sync_providers` — extracted
  provider gathering so bridges can union their configuration
  records; the stock bridge adds operation types.
- `l10n_pt.fiscal.document._select_related_ref_models` gains
  `stock.picking`, so `_register_document(source=picking)` links
  guias to their delivery.

## Non-goals (first iteration)

- No provider adapter issues guias yet — the FaturaCerto `/guias`
  endpoints and an InvoiceXpress-equivalent transport/shipping mapping
  are follow-ups. `_is_available` on existing adapters must tolerate
  receiving a `stock.picking.type`.
- (Re)print-triggered issuance, email delivery of the guia, transport
 -specific fields (license plate, VAT exemption reason, due date) from
  the InvoiceXpress module.
- `l10n_pt_sale_fiscal_provider` (commercial documents OR/PF/NE).

## Tasks

- [x] Scaffold module, operation type config, picking mixin and
      lifecycle hooks
- [x] Framework extension hooks (series source, sync providers,
      related_ref)
- [x] Views and tests
- [x] Provider adapter support for guias (FaturaCerto `/guias` via
      `l10n_pt_stock_faturacerto`)
- [ ] InvoiceXpress-equivalent transport adapter, transport document
      fields and email delivery

### ST-PDF: Issuance PDF retry and chatter attachment

**2026-12-17 decision:** Transport PDFs render asynchronously on the
provider, so the issuance-time sync retries instead of almost always
missing the copy, and the issuance chatter note carries it.

- [x] `_l10n_pt_sync_document_pdf` retries a still-rendering PDF (the
  provider's pending user error) up to four times, two seconds apart.
- [x] `_l10n_pt_notify_document_issued` posts an internal note with the
  provider PDF attached when the sync fetched it.

### ST-POLICY: Guide issuance policy modes

**Status:** accepted
**Date:** 2026-12-18
**Related:** `l10n_pt_account_fiscal_provider/readme/SPECS.md`
("Issuance and PDF-fetch eagerness")

- [x] The provider's `guide_policy` governs validation-time issuance.
  `automatic` (default) keeps the original behavior: pre-flight at
  validation, blocking issuance, PDF poll. `manual` skips validation
  issuance entirely and blocks the delivery-slip print of validated
  docless pickings. `on_print` issues best-effort at print time.
- [x] Non-validated pickings always print the uncertified slip in every
  mode — no fiscal document could represent them yet.
