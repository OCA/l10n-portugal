# Sales fiscal documents

**Status:** in progress
**Date:** 2026-12-15
**Related:** `l10n_pt_stock_fiscal_provider/readme/SPECS.md`

## Contract

- Managers configure a provider per Portuguese fiscal company. No provider
  means ordinary Sales behavior. Sales confirmation and emailing do not
  issue or cancel fiscal documents; printing a report does.
- The document type follows the report being printed, not a stored choice:
  the quotation report issues OR on draft/sent orders and NE once confirmed,
  and the pro-forma report issues PF. Printing an unmapped report or state
  issues nothing. Providers may remap a type they cannot issue (InvoiceXpress
  maps NE to OR). Adapters advertise which types they can issue; an
  unsupported type stops before any provider request.
- Printing reuses the latest active document of the report's type while its
  stored payload hash still matches the order; a changed payload issues a
  new version automatically. Providers that cannot describe their payload
  always reuse. The fiscal tab's Issue button always publishes a new
  version explicitly. Fiscal Documents lists issued and annulled entries.
  A successful issue records the provider identity and number, the AT type,
  the commercial family, the source order, and the payload hash. Order
  cancellation does not silently void documents: annul active documents
  first. An order with any fiscal history cannot be deleted. Other orders
  and normal invoicing are unaffected.
- Sales users must have access to the source order to read fiscal rows and
  write access to issue or annul them. Only the chosen active fiscal row is
  annulled. The reason is required and is sent to the provider before Odoo
  marks the registry row cancelled. This does not cancel the order. Do not
  display the issued PDF as the current PDF of an annulled document.
- InvoiceXpress issues OR via `quotes` and PF via `proformas` (v2 estimates).
  NE has no InvoiceXpress endpoint, so the adapter maps a confirmed order's
  print to OR. Reuse existing company API credentials. Issue with an explicit
  stable order/type reference for reconciliation; do not blindly retry an
  uncertain outcome as a new fiscal document.
- InvoiceXpress v1 scope: EUR orders and positive-quantity priced product
  lines with one supported percent tax per line (including a supported
  exemption reason for zero VAT). Use untaxed unit prices, preserve discounts
  and quantity, and omit sections/notes as line items. Reject unsupported
  monetary inputs before remote issuance. Use the invoice address for the
  customer. Compare the provider draft's total with the Odoo order total at
  EUR precision before finalizing: if the amounts differ or can't be compared,
  report the draft ID and do not finalize. Use the provider's default sequence
  in v1; per-document selection
  and series sync are deferred. Fetch PDF best-effort after issuance and
  retain a validated provider preview link as fallback. Never substitute
  the ordinary quotation report for a fiscal PDF.

## Delegated Tasks

The task ID names the assignment in implementation and review reports.
Tests and implementation are assigned separately. No implementation task can
change the acceptance assertions to match its code.

### SF-01: Acceptance tests

**Scope:** `tests/` in both sales fiscal addons; no production files.
**Handoff:** both suites must exercise user actions. Use a provider stub for
the sales bridge and mock HTTP for InvoiceXpress. Never use live credentials.

- [x] Cover issuance for OR/PF/NE in the allowed states and confirmation without issuance.
- [x] Cover active duplicates, scoped annulment and replacement, deletion/cancellation guards, and unauthorized access.
- [x] Cover v2 OR/PF request shapes, NE rejection, tax-inclusive prices, unsupported taxes, and draft-total mismatch before finalization.
- [x] Review assertions against the contract, independent of implementation.
- [x] Confirm the suites run and pass on Odoo 20 (11 tests, no skips or failures).

### SF-02: Provider-neutral Sales bridge

**Scope:** `l10n_pt_sale_fiscal_provider/` except `tests/` and this spec.
**Handoff:** supply company configuration, order actions and views, and
registry history with source-order access. Implement the provider hooks
`_get_sale_document_types(order)`, `_issue_sale_fiscal_document(order)`,
and `_void_sale_fiscal_document(order, fiscal_document, reason)`. Issuance
returns registry values; the bridge owns registration and order audit.

- [x] Add company setup, the transport-style fiscal tab, and the history button.
- [x] Guard issuance by state, supported type, provider availability, and order write access.
- [x] Add per-document annulment with a reason and protect order history.
- [x] Prevent unsupported types from showing an enabled Issue button. Keep server-side checks for direct calls.
- [x] Make the internal registry source-resolution switch non-forgeable from RPC context.
- [x] Complete integration review of registry access and native Sales behavior.

### SF-03: InvoiceXpress Sales adapter

**Scope:** `l10n_pt_sale_invoicexpress/` except `tests/`.
**Handoff:** use the accounting connector's existing API client and company
credentials. For v2 estimates, `quotes` and `proformas` both use a `quote`
wrapper. Do not expose or emulate NE in this adapter.

- [x] Add request preparation, local preflight, draft total validation, and finalization.
- [x] Add selected-document annulment and best-effort retrieval of the issued PDF.
- [x] Document how to reconcile uncertain requests; a reference is not an idempotency key.
- [x] Verify the adapter against HTTP fixtures on Odoo 20 (5 tests).

### SF-04: Integration and verification

**Scope:** verification and reports only; production or test fixes return to
the corresponding task. No database drops, live provider requests, or Git
history changes.

- [x] Prepare an isolated Odoo 20 database with Sales and the accounting connector.
- [x] Install both sales fiscal addons together (`oca-sale-fiscal-verify`).
- [x] Run both tagged suites (SF-01: 6 bridge tests and 5 adapter tests passed).
- [x] Compile the inherited Sales form in Odoo.
- [x] Generate and check the OCA README and add-on description files.
- [x] Clear scoped pre-commit findings and review the final diff. The last change
  only adjusted the placement of a lint suppression; its targeted hook passed.

## Before production use

- [ ] Verify OR and PF issue, preview/PDF, and annulment in an InvoiceXpress
  sandbox. Local verification used mocked HTTP only.
- [ ] Add an NE-capable provider if NE issuance is required in production.

## Review Follow-Up

### SF-05: Regression coverage

- [x] Test that a second issuance after an ambiguous estimate POST does not POST again.
- [x] Test same-name client conflicts, account switching, and retrying a pending PDF.
- [x] Preserve existing issuance, currency and authorization assertions.
- [x] Test same-type issuance and annulment, and read-only recovery after a lost finalize response.

### SF-06: Registry and Sales simplification

- [x] Supersede the one-active-document-per-type rule: normal Issue rejects
  an active duplicate, but the fiscal tab offers an explicitly confirmed
  Issue Additional Document action for a deliberate same-type issuance.
  An order can carry multiple documents, including different types and
  providers. Company setup applies only to the next issue; each registry
  row retains its own type, provider and provider account.
- [x] Use registry rows for the last issued number, counts and per-document annulment audit. Remove duplicated fiscal identity/audit fields on Sales orders.
- [x] Separate valid registry reference models from automatic matching candidates. Sales links remain explicit.
- [x] Scope remote identity by provider account for Sales; other adapters use the legacy default scope.
- [x] Add an explicit PDF retry on a readable, active Sales document. A pending or failed retry must not clear an existing PDF or substitute a native quotation.
- [x] Keep cancellation preflight before related draft invoices can incur remote side effects, including when direct state writes are guarded.

### SF-07: InvoiceXpress safety

- [x] Resolve the invoice-address partner to a verified provider client ID. Never allow InvoiceXpress's fallback by name to select an unverified client.
- [x] Pin the normalized, non-secret issuing account. Refuse annulment and PDF requests if current credentials now target a different account or if the issuing account is unknown.
- [x] Make one estimate POST per issuance attempt. Persist a claim in an independent transaction before the estimate POST, keyed by company, order, AT type and issuance number. Main-transaction rollback must not remove it. The claim has no foreign key to the order, so it can be committed while the order is locked.
- [x] Keep a stable reference and record the remote ID when known. If the prior attempt has a known ID, allow read-only reconciliation of an already finalized matching estimate. An unknown, still-draft or mismatched outcome must fail closed with instructions; never blindly repost or re-finalize.
- [x] Surface local configuration failures and separate them from wire failures. Check account identity at issuance or before using a historical remote ID; do not expose secrets from transport exceptions.

### SF-08: Review and verification

- [x] Review regression expectations and implementation diff independently.
- [x] Verify the affected Odoo suites (23 passed) and scoped OCA hooks (last Ruff-only test changes checked with targeted hooks). No live provider calls or Git history changes.

### SF-09: Simplify uncertain issuance

**2026-12-15 decision:** Keep explicit issuance synchronous for now. This
supersedes the Sales-only durable attempt and automatic recovery decisions
in SF-05 and SF-07. Do not add a shared queue in this change.

- [x] After local validation, each explicit action sends one estimate POST
  and finalizes only a confirmed, matching draft. If a create or finalize
  response is uncertain, do not retry within the action or register an
  unconfirmed document. Report the account, reference and known remote ID
  so the user can reconcile in InvoiceXpress before issuing again.
- [x] Remove the Sales-only attempt model and its automatic reconciliation.
  No automatic duplicate guarantee after an uncertain result or rollback.
  Keep the reference and the ordinary active-document check.
- [x] Verify single-action failure behavior with mocked HTTP. All 17 Sales
  tests passed on a fresh Odoo 20 database; no existing tables were dropped.

### SF-10: Simplify the Sales form and reference matching

**2026-12-15 decision:** Supersedes the order-level last-issued summary and
the separate matching-candidates hook. Keep eager PDF fetching unchanged.

- [x] Show document numbers in Fiscal Documents only. Keep separate Issue
  and Issue Additional Document confirmations, without a duplicate warning.
- [x] Keep Sales Order as an explicit registry reference. The existing
  automatic matcher skips models without `l10n_pt_doc_id`, including Sales.
- [x] Run scoped pre-commit and the registry and Sales bridge suites
  (13 tests passed).

### SF-11: Report-driven document types and payload versioning

**2026-12-16 decision:** Supersedes the order-level document-type selection
and the one-active-document-per-type issuance rules.

- [x] Remove `sale.order.l10n_pt_doc_type`. The fiscal document type is
  derived from the printed report and order state: quotation report → OR
  (draft/sent) or NE (confirmed), pro-forma report → PF. The Issue button
  publishes a new version of the order's current-stage type.
- [x] Printing a mapped report auto-issues the missing document and streams
  the stored provider PDF; orders without a stored PDF render the native
  report marked NON-CERTIFIED.
- [x] Store `payload_hash` on each sales registry row. Printing compares
  the provider's current payload hash with the latest active document and
  issues a new version only when the fiscal content changed; providers
  without payload tracking always reuse.
- [x] InvoiceXpress maps the confirmed-order NE to OR and exposes its
  estimate content plus invoice-address client values as the payload.

### SF-12: Two-step pro-forma sending

**2026-12-16 decision:** Sending a pro-forma requires a fiscal document
issued beforehand; the report keeps auto-issuing when printed directly.

- [x] `l10n_pt_proforma_current` is true while an active PF document's
  payload hash matches the order; editing the order revokes it.
- [x] `l10n_pt_can_issue_proforma` mirrors the issuance availability
  checks for the PF type.
- [x] The core *Send PRO FORMA Invoice* buttons hide while a provider is
  configured and no current PF exists; an *Issue Proforma* button takes
  their place and issues the PF document explicitly.

### SF-13: Header issue button and gated e-mail sending

**2026-12-16 decision:** The manual issuance action lives in the form
header, and sending the quotation or order by e-mail requires a current
fiscal document of the order's stage type, mirroring the pro-forma flow.

- [x] `l10n_pt_primary_current` is true while an active document of the
  primary type (OR on draft or sent quotations, NE on confirmed orders,
  before provider remapping) matches the order payload hash.
- [x] The core *Send* buttons hide while a provider is configured and no
  current document exists; printing once or using the header button
  creates it.
- [x] The *Issue Fiscal Document* button moved from the fiscal tab to the
  header; it always publishes a new version when issuance is available.

### SF-14: Explicit issuance, blocking print, chatter trail

**2026-12-17 decision:** Printing never issues fiscal documents. Certified
numbering is consumed only by the explicit issue actions, because issuance
inside the render path is slow, races concurrent prints, and cannot serve
the asynchronously generated provider PDF on first print.

- [x] Printing or sending a report whose type is issuable but has no
  current document raises a blocking error naming the issue action;
  `action_quotation_send` checks before opening the composer.
- [x] When issuance is impossible (no provider, inactive or unavailable,
  unsupported type), printing falls back to the uncertified native render
  instead of deadlocking; a valid document with a pending provider PDF
  also falls back, since the legal document exists.
- [x] The header *Issue Fiscal Document* button shows exactly while no
  current document exists; the core Send/Print visibility is unchanged.
- [x] The pro-forma flow follows the same rule through *Issue Proforma*.
- [x] Issuance posts an internal note on the order chatter with the
  provider PDF attached.

### SF-15: Print-time issuance under the On Print policy

**Status:** accepted
**Date:** 2026-12-18
**Related:** `l10n_pt_account_fiscal_provider/readme/SPECS.md`
("Issuance and PDF-fetch eagerness")

- [x] The provider's `quotation_policy` governs the print/send rules of
  SF-14. `manual` (default) keeps SF-14 unchanged: explicit issuance,
  blocking print/send. `on_print` never blocks: printing or sending
  issues best-effort, and a failed issuance degrades to the uncertified
  render.
- [x] Only a document whose payload hash still matches the order may
  back a print; a stale document never serves as the certified copy,
  whatever the policy.
