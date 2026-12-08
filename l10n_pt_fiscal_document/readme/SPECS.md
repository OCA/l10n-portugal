# Fiscal documents — spec

**Status:** draft
**Date:** 2026-12-06 (revised 2026-12-07: module split, source link
and lifecycle)
**Scope:** `l10n_pt_fiscal_document` (registry, implemented),
`l10n_pt_account_fiscal_provider` (provider contract + account
bridge, implemented), `l10n_pt_account_faturacerto` (first adapter,
implemented).
**Related:** `docs/L10N_PT_INVOICE_API.md`, FaturaCerto OpenAPI
(`/tmp/fc-openapi.yaml` cache)

## Context

Providers report fiscal documents that do not map 1:1 onto Odoo
documents. The known families:

- **Invoice documents (FT/NC/ND)** — issued 1:1 at invoice confirm.
  Already covered by `l10n_pt_doc_*` fields; they also get registry
  rows (decided 2026-12-06).
- **Recibos (RG)** — prove a payment event; issued and voided through
  the provider's `/recibos` endpoints.
- **Guias de transporte (GT/GR/GA/GC)** — cover a stock picking
  delivery; one picking can produce several.
- **Documentos comerciais (OR, PF, NE)** — cover a sales order; one
  sales order can produce several. OR = orçamento, PF = pró-forma,
  NE = nota de entrega.

Payment matching in Odoo is messy: users reconcile payments and credit
notes to invoices manually, and `account.partial.reconcile` rows are
volatile. Fiscal issuance must therefore never be an immediate side
effect of reconciliation — it hangs on user-confirmed lifecycle
points.

FaturaCerto API surface (OpenAPI 3.1): invoice docs via
`POST /documentos`; OR/PF via `POST /comerciais` (enum `[OR, PF]` —
NE is missing, see Open questions); guias via `POST /guias`
(`GT/GR/GA`, GC retired); receipts via `POST /recibos` (idempotent on
`referencia_externa`: new = 201, replay = 200),
`POST /recibos/{id}/anular`, `GET /recibos/{id}/pdf`. Document
`estado_pagamento`: `em_aberto`, `parcial`, `pago`, `nao_aplicavel`.

## Module layout (revised 2026-12-07: chained bridges)

- **`l10n_pt_fiscal_document`** — abstract registry: the
  `l10n_pt.fiscal.document` model, its views and the
  Invoicing menu. Depends on `account` only for the menu parent and
  the `related_ref` selection; no workflow, no triggers, no provider
  contract. Must survive the uninstall of the bridge modules
  (provider identity is a code `Char`, not a relation).
- **`l10n_pt_account_fiscal_provider`** — the account bridge: the
  `l10n_pt.fiscal.provider` contract and registry (one model, adapter
  code as a `selection_add` discriminator, like `payment.provider`),
  `fiscal.provider.mixin` + `fiscal.series`,
  the `account.journal` provider pointer, the `account.move` /
  `account.payment` orchestrators and the registry glue (smart
  buttons, draft/unlink guards, `related_ref` selection).
- **`l10n_pt_stock_fiscal_provider` / `l10n_pt_sale_fiscal_provider`**
  — future bridges, chained on the account bridge: they extend the
  mixin onto `stock.picking` / `sale.order`, add their own provider
  pointer and triggers, and extend `_select_related_ref_models`.
- **`l10n_pt_account_faturacerto`** — the FaturaCerto adapter:
  payload building, remote calls, registry writes. Extends
  `l10n_pt.fiscal.provider` and implements its contract.

Dependencies: `l10n_pt_fiscal_document` depends on `account`;
`l10n_pt_account_fiscal_provider` depends on `account` and
`l10n_pt_fiscal_document`; `l10n_pt_account_faturacerto` depends
on `l10n_pt_account_fiscal_provider`, `l10n_pt` and
`l10n_pt_fiscal_document`.

## Spec

### Trigger model — user-confirmed points only

Fiscal documents are issued at explicit lifecycle points, never as
silent automation:

| Odoo document | Fiscal docs | Trigger |
|---|---|---|
| `account.move` (customer invoice) | FT/NC/ND, 1:1 | post/confirm (existing flow) + registry row |
| `stock.picking` (delivery) | guias GT/GR/GA, N per picking | confirm OR (re)print |
| `sale.order` | OR, PF, NE | confirm OR on/before print |
| invoice `payment_state = paid` | RG, 1 per invoice | print request OR batch sweep (mass action, cron, period close) |
| invoice leaves `paid` | RG anulación | **immediate** on unreconcile/state change |

Issuance is deliberately lazy; voiding is deliberately eager — a
stale receipt claiming payment is worse than a missing one.

### Registry model (`l10n_pt.fiscal.document`)

- Identifies every fiscal document a provider reports: identity
  (provider code, company, AT `doc_type`), remote id,
  `numero_completo`→`name`, ATCUD, state, date, total,
  currency, environment, `referencia_externa`, PDF link, Odoo link.
- `doc_type` is the AT document type code (`FT`, `NC`, `ND`, `RG`,
  `GT`, `GR`, `GA`, `OR`, `PF`, `NE`) as a Selection provided by an
  overridable method so providers can extend it. `state` is the local
  lifecycle (`done`/`cancel`) — registration creates `done` rows
  directly since the remote document already exists; the provider's
  own `estado` is not mirrored.
- `document_kind` is a **required** normalized `Selection` set by the
  adapter at registration (`invoice`, `receipt`, `transport`,
  `commercial`, `other`) — it lets consumers filter without knowing
  the provider's `doc_type` vocabulary.
- Uniqueness: `(provider, company_id, doc_type, remote_id)`; writes
  only through `_register_document(vals)`, idempotent on those keys.
- `related_ref` (`fields.Reference` → `account.move`,
  `account.payment`) links the registry row back to the Odoo document
  it was issued from. The registry owns the link — callers never pass
  `related_ref` in `vals`; they may pass the source record itself
  (see *Source link and lifecycle*).
- `pdf_attachment_id` links the PDF `ir.attachment` — adapters reuse
  the attachment already cached on the source document instead of
  duplicating bytes; the module stores no binaries itself.
- Rows are read-only for users (writes go through `sudo()` in
  `_register_document`); the registry is an audit trail, not an
  editable list.
- Invoice docs (FT/NC/ND) get registry rows at issuance: the provider
  issue path registers the row; `related_ref` is resolved by the
  registry itself.

### Source link and lifecycle (decided 2026-12-07; void-on-transition
revised 2026-12-08; orchestrators re-homed 2026-12-09)

- **Trigger**: the fiscal-document lifecycle hangs on the *source*
  document's state transitions, not on the registry row. The
  orchestrators live in `l10n_pt_account_fiscal_provider`:
  `account.move._post` calls `l10n_pt_create_document()` on each
  eligible posted move; `account.move.button_cancel` resolves every
  provider upfront and calls `_cancel_fiscal_document` per issued document;
  `account.move.button_draft`/`write` and `unlink` enforce the
  audit-trail guards.
- **Contract**: providers implement `l10n_pt.fiscal.provider`
  methods on their own model (`_create_fiscal_document`, `_cancel_fiscal_document`,
  `_get_fiscal_document_pdf`, ...), resolved per source
  via `l10n_pt_doc_provider_id.code` — the same dispatch shape as
  `delivery.carrier`. Provider code never extends `account.move`.
- **Ordering rule**: both directions are remote-first inside the
  source's transaction — issuance calls the provider during `_post`
  (`remote_id` only exists after the API response) and void calls
  `_cancel_fiscal_document` before the local cancel in `button_cancel`. A
  provider failure aborts the transition and rolls back everything;
  `_register_document`/`_cancel_fiscal_document` idempotency makes retries
  safe.
- **no deletion**: `unlink()` on `account.move`/`account.payment`
  raises `UserError` when any registry row is linked — sources are
  part of the audit trail and cannot be deleted, not even after
  their documents were voided (rows keep a valid `related_ref`).
- **Draft-reset guard**: moves with linked `done` registry rows
  cannot return to draft — corrections go through credit notes.
  Payments may return to draft: the transition voids the issued
  document first (same remote-first ordering as cancel) and
  reconfirming issues a new one. `account.move.button_cancel`
  additionally refuses to cancel the journal entry of a payment
  that has `done` registry rows, so payments are cancelled
  explicitly and their documents voided through their own flow.
- **`related_ref` is owned by the registry.** Callers never pass
  `related_ref` in `vals`. `_register_document(vals, source=None)`
  accepts the source record explicitly — the common case, since
  registration is triggered from the source document's own confirm
  flow and an explicit link cannot mismatch. When `source` is not
  given (out-of-band reports, backfills), `_resolve_related_ref(vals)`
  derives it: for each model in `_select_related_ref_models`, find
  the document carrying the same provider identity —
  `l10n_pt_doc_id == remote_id`, plus provider code when
  `l10n_pt_doc_provider_id` exists. The lookup is duck-typed
  (`"l10n_pt_doc_id" in model._fields`) so the registry keeps its
  independence from the bridge modules. `_select_related_ref_models`
  lists `account.move` and `account.payment` (this module's `account`
  dependency); each bridge extends it with the source models it
  orchestrates. A unique match links; no match or several
  candidates leave `related_ref` empty.
- **Cancel keeps the link.** `action_cancel` leaves `related_ref`
  intact — the audit trail preserves what the document was issued
  from. Smart buttons on `account.move`/`account.payment` count and
  list `done` and `cancel` rows, so a voided document stays visible
  on the cancelled source; guards and PDF selection keep using only
  `done` rows.
- **Draft state — evaluated, not adopted.** A `draft` state
  ("registered intent, issuance pending") was considered so a source
  confirm could record intent before the provider call — the
  InvoiceXpress precedent keeps fiscal documents in draft on
  validation errors. Rejected: keeping a failed row requires the
  orchestrator to catch the provider error instead of raising, which
  inverts the strict contract and lets a source post with an
  unconfirmed AT document; the rollback handling (errored rows,
  uniqueness re-keyed on `referencia_externa`, orphan semantics, a
  retry sweep, per-`document_kind` failure policy) costs more than
  the failure visibility it buys — the `UserError` already surfaces
  the failure and the unposted source is itself the record.
  Registration stays call-then-record: the row only exists after
  the provider confirms issuance, `remote_id` is required. Revisit
  if issuance becomes asynchronous or deferred (e.g. batch sweeps):
  then `draft` carries `referencia_externa` as identity, `done`
  means provider-confirmed, `cancel` means abandoned pre-issuance.

### Guias and sales-order documents (future consumers)

- One `stock.picking` delivery can produce several guias; issuance
  on confirm or (re)print. Guide lifecycle (AT communication,
  contingency, regularization) is provider state on the registry row.
- One `sale.order` can produce several comercial documents (OR, PF,
  NE); issuance on confirm or on/before print.
- **NE gap**: FaturaCerto `/comerciais` accepts only `OR`/`PF` — NE
  (nota de entrega) has no provider type yet. Open question: request
  NE support, map NE to another type, or keep NE internal.
- Both are out of scope for the first iteration; the schema must not
  preclude them (generic `doc_type`, typed link fields added by the
  consumer module).

## Alternatives considered

- **Fields on `account.move`/`account.payment`** — rejected: wrong
  grain for M:N settlement and transport documents.
- **Typed models per document kind** — rejected for now: duplicates
  identity fields; satellite models remain possible later.
- **Polymorphic link table** (`res_model`/`res_id`/`role`/`amount`) —
  superseded 2026-12-06 by typed fields once cardinality became fixed
  (one receipt per invoice); itself superseded by `related_ref`
  (`fields.Reference`) once guias/sales-order documents made a second
  typed link inevitable.
- **Registry inside `l10n_pt_account_fiscal_provider`** — rejected
  2026-12-06: `l10n_pt_fiscal_document` is independent and survives
  that module's uninstall.

## Non-goals

- e-Fatura / AT direct integration; the registry stores what providers
  report.
- Multi-invoice receipts and `compensacoes[]` — never used.
- Talão de circulação, MB WAY / PSP payment links.
- Picking guides and sales-order documents implementation (schema
  must not preclude).

## Open questions

- NE provider mapping (see above).
- Whether `l10n_pt_doc_*` mixin fields become a cache over registry
  rows once FT/NC registration lands.
- Batch trigger surfaces: which of mass action / cron / period-close
  hook ships first.

## Tasks

- [x] Scaffold `l10n_pt_fiscal_document`: registry model, security,
      views (storage only)
- [x] `related_ref` (`fields.Reference`) replaces `settled_move_id`;
      FT/NC registry rows registered at invoice issuance
- [x] FaturaCerto adapter: invoice/credit-note registry rows at
      issuance
- [x] `_register_document(vals, source=None)` + `_resolve_related_ref`
      fallback; callers pass the source record, never `related_ref`;
      smart buttons and action domains include `cancel` rows
- [x] Source-side guards moved into `l10n_pt_account_fiscal_provider`:
      `write()` draft-reset block and `button_cancel` payment-entry
      guard on `account.move`, `unlink()` block on both
      `account.move`/`account.payment`; smart buttons (now on the
      provider mixin) and `_select_related_ref_models` extension
- [x] Remove the dormant `_l10n_pt_fiscal_document_*` hook contract
      from `account.move`/`account.payment` — superseded by the
      `l10n_pt.fiscal.provider` contract (provider methods on the
      provider model, resolved per source document); lifecycle tests
      rewritten as source-guard tests in the bridge module
- [x] Rename `l10n_pt_invoice_provider` →
      `l10n_pt_account_fiscal_provider`; models renamed to
      `l10n_pt.fiscal.provider`, `l10n_pt.fiscal.provider.record`,
      `l10n_pt.fiscal.provider.mixin`, `l10n_pt.fiscal.series`
- [x] FaturaCerto `_cancel_fiscal_document`: flip the linked registry row to
      `cancel` after a successful remote annulment (registry mirrors
      remote state)
