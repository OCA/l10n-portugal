# Document series selection — spec

**Status:** draft
**Date:** 2026-12-06
**Scope:** `l10n_pt_account_fiscal_provider` contract; adoption by provider
modules (`l10n_pt_account_faturacerto` first; InvoiceXpress, Moloni and
Vendus evaluated per provider)
**Related:** `readme/SPECS.md` (provider contract and document identity),
`docs/L10N_PT_INVOICE_API.md` (provider survey)

## Context

Portuguese certified invoicing issues documents on fiscal series that
must be communicated to the AT before use. Providers differ in what the
API exposes:

- **FaturaCerto** — `GET /series?tipo_documento=` lists per-type series
  with eligibility metadata; `serie_id` selects at issuance; `POST
  /series` + `/comunicar` manage the lifecycle.
- **InvoiceXpress v3** — `GET /sequences` lists account-global series
  (`id`, `serie_name`, `status`, `is_default`, `register_status`,
  `archived`); `sequence_id` and `manual_sequence_number` are accepted
  at document creation; `POST /sequences` creates and can AT-register.
- **Moloni** — document sets are the numbering series;
  `documentSetsForDocument(companyId, documentTypeId)` lists them per
  document type with `active_by_default`; `document_set_id` is
  mandatory at insert.
- **Vendus** — series exist but are bound to stores: each store is one
  automatically-created fiscal series that cannot be configured, and
  the document API has no series field. Choosing a series means
  choosing a register/store (`register_id`), which the journal already
  configures — no per-document series selection.

Series are remote, provider-owned objects, but users need to pick them
in three places: journal defaults, individual documents, and a
management UI. Hitting the provider API on every form load is slow and
fragile, and free-text series codes on journals are typo-prone. A local
mirror of the remote series gives referential integrity, fast pickers,
and a natural home for the management workflow.

## Spec

### Local series model

- `l10n_pt.fiscal.series` mirrors the series a provider exposes:
  - `provider_id` — the `l10n_pt.fiscal.provider` the series
    belongs to; `provider_code` (stored related) for simple domains.
  - `company_id` — series are company-scoped (FaturaCerto: per empresa;
    InvoiceXpress/Moloni: per account/company).
  - `remote_code` — the provider-native identifier as a string
    (`serie_id`, `sequence_id`, `document_set_id`); unique per
    provider + company.
  - `code`, `doc_type`, `name` — `doc_type` is a closed selection of
    the current AT document type table (SI `FT`/`FS`/`FR`/`NC`/`ND`,
    PY `RC`/`RG`, MG `GT`/`GR`/`GA`/`GC`/`GD`, WD `CM`/`CC`/`FC`/`FO`/
    `NE`/`OU`/`OR`/`PF`/`RP`/`RE`/`CS`/`LD`/`RA`) the series serves —
    providers expose different subsets (FaturaCerto's `/series` enum
    is narrower, Moloni covers purchase orders and quotes, InvoiceXpress
    uses global series), so the selection mirrors the legal vocabulary
    rather than any single provider's enum. Empty means the series
    serves every type (InvoiceXpress global sequences). `name` is the
    display label supplied by the provider at sync time.
  - `active` — local enable flag. New mirrors start active and sync
    never rewrites it, so a stored choice is honored across syncs;
    sync only deactivates mirrors missing from a full provider
    listing. Remote issuability (communicated, in-year, not closed)
    is enforced at issuance, not stored here.
  - `metadata` — provider-specific extras kept as JSON (year,
    communicated state, recovery flag, ...) for display and debugging.
- Records are created and refreshed only by provider sync — users do
  not edit them. Access: read for internal users, write for
  administrators; sync writes with `sudo()`.
- Sync never deletes records: a series missing from a sync result is
  marked `active = False` when the provider reports the full list, and
  left untouched when the provider cannot tell.

### Sync contract

- `l10n_pt.fiscal.provider._sync_document_series()` upserts
  `l10n_pt.fiscal.series` records for `self.env.company`. Default is
  a no-op — providers without a series API keep their own defaults.
- Providers return the number of records written (for user feedback).
- Sync is explicit, never implicit: a "Sync" action on the series list
  calls it once per provider configured on the current company's
  journals. Issuance always revalidates against the live API, so a
  stale mirror fails loudly instead of silently misfiling.

### Capability contract

- `l10n_pt.fiscal.provider._supports_document_series(document)` returns
  whether the provider can issue `document` on a chosen series.
  Default `False`; providers return `True` only for document types
  they issue (FaturaCerto: FT/NC account moves).

### Document series field

- `l10n_pt.fiscal.provider.mixin.l10n_pt_doc_series_id`: Many2one to
  `l10n_pt.fiscal.series`, `copy=False`, `ondelete="restrict"`.
- Empty means *provider default*: the provider's own resolution chain
  (journal pin, provider-side default flag, or newest eligible series).
- On `account.move`, confirming a document that will actually be issued
  (`l10n_pt_doc_enabled`) on a series-capable provider requires the
  field to be filled — `_post` raises a `UserError` before any remote
  call. The journal pin only prefills the draft default at creation;
  it does not satisfy the requirement on its own. Providers without
  series support (`_supports_document_series` false) and journals
  whose provider cannot issue are unaffected.
- On `account.payment`, a payment that liquidates issued fiscal
  documents (non-empty `_l10n_pt_receipt_lines`) requires the field
  to be filled before its receipt is issued: the partial-reconcile
  hook raises a `UserError`, which also rolls the payment posting
  back when the register wizard created it in the same transaction.
  Providers opting out of automatic receipt creation through
  `_auto_create_payment_receipts(journal)` skip the requirement and
  hide the wizard pick. Otherwise, the `account.payment.register`
  wizard prefills the pick from the fiscal journal's receipt pin at
  creation, and the payment form keeps the field editable until the
  receipt is issued so a posted payment can still be fixed before
  reconciliation.
- The picker is visible on `account.move` when the journal has a
  fiscal document provider set — provider availability is only
  required for issuance — and stays visible for a stored pick even
  after the journal provider is removed, so the choice can be
  reviewed or cleared.
- The form domain restricts choices to the document's provider,
  company, active records and the series family of the Odoo document
  type — `account.move` maps `move_type` to AT families
  (`out_invoice` → FT+FR, `out_refund` → NC, debit notes → ND) so a
  typed pick never narrows the picker; untyped (`doc_type` empty)
  series are always accepted. RPC writes bypass the
  domain — providers MUST validate the stored record at issuance:
  its `remote_code` must resolve to an eligible remote series inside
  `_create_fiscal_document`, or a `UserError` is raised while
  building the payload, before any remote document exists.
- The field is editable on drafts and readonly afterwards; the stored
  value is kept for audit after issuance.
- The document type is derived, not editable: the provider's
  `_get_document_type` maps the Odoo document (move type, debit
  origin) and a typed series pick decides the remote type — picking
  an FR series turns the invoice into an invoice-receipt. The stored
  `l10n_pt_doc_type` mirrors the derivation and resyncs on series or
  provider changes while the document is an unissued draft.
- The choice applies only to the document's own type. It never leaks
  into other document types the provider issues for the same record.
- The form domain matches the series `doc_type` selection against the
  AT families of the Odoo document type, so providers MUST return AT
  document type codes (`FT`, `NC`, ...) from `_get_document_type` for
  typed series to be offered; providers returning other vocabularies
  only get global (`doc_type` empty) series in the picker.

### Journal defaults (updated 2026-01-27, revised)

- **Supersedes:** the earlier "Journal defaults stay provider-specific"
  decision below, and the Many2many pin list that followed it. Journal
  default series are generic framework configuration: `account.journal`
  carries one Many2one per document family —
  `l10n_pt_doc_series_invoice_id` (FT, with FR accepted as the
  invoice-receipt alternative), `l10n_pt_doc_series_credit_note_id`
  (NC), `l10n_pt_doc_series_debit_note_id` (ND) and
  `l10n_pt_doc_series_receipt_id` (RG) — each `check_company`,
  domain-filtered to the journal's provider, company, active records
  and compatible `doc_type`. The receipt slot is accepted on sales
  and bank journals; the accounting slots only on sales journals.
  One slot per family makes ambiguity impossible by construction;
  document types without a slot (transport documents, ...) fall
  through to the provider default.
- `account.journal._l10n_pt_doc_series(doc_type)` resolves the pin for
  a document type through `_l10n_pt_doc_series_fields` (FT and FR
  share the invoice slot): only series matching the journal's provider
  and company qualify, and the series' own `doc_type` must equal the
  requested type — an FR series pinned as the invoice default serves
  FR documents once a provider issues them, never FT ones. Untyped
  series cannot be pinned. Providers MUST treat the result as a hint
  and revalidate its `remote_code` against the live API at issuance.
- Series pins are journal-scoped and journal-type-bound: sales
  journals accept the invoice (FT/FR), credit note (NC), debit
  note (ND) and receipt (RG) slots — receipts follow the invoice's
  series family; bank journals accept the receipt slot alone, as
  the fallback for payments unrelated to any invoice. A constraint
  rejects pins on the wrong journal type. Documents resolve pins
  through `_l10n_pt_fiscal_journal()`: a payment settling an invoice
  uses the invoice journal's receipt pin even when the provider
  itself is inherited the same way; a standalone payment falls back
  to its own bank journal's pin.
- Provider defaults compose as: document choice → journal pin →
  provider fallback (newest eligible, `active_by_default`, account
  default). On `account.move` the journal pin additionally prefills
  `l10n_pt_doc_series_id` at creation when the field is empty, so the
  picker usually arrives already filled; the user can still change it
  before confirming. The `account.payment.register` wizard prefills
  its Receipt Series the same way from the fiscal journal's receipt
  pin. Providers whose remote model has no per-document
  series selection ignore the fields entirely.
- The mixin exposes `_l10n_pt_doc_series_for(doc_type)` implementing
  the document-choice → journal-pin precedence, discarding a stale
  pick left over from another provider. Providers MUST use it (or
  reproduce the same precedence) instead of reading
  `l10n_pt_doc_series_id` and `journal_id._l10n_pt_doc_series`
  separately.

### Known limitations

- `UNIQUE(provider_id, company_id, remote_code)` assumes one remote
  series mirrors to one row. A provider whose single remote series
  serves several document types (Moloni document sets) cannot split
  it per type: it must mirror as a global (`doc_type` empty) row —
  over-offering is backstopped by issuance-time remote validation —
  or encode the type in `remote_code`.
- Sync is scoped to `env.company`: multi-company users sync each
  company by switching to it, while the series list shows every
  company the user can access.
- `active` is a local flag, not a remote-issuability cache: sync
  creates mirrors active and leaves the flag alone afterwards, only
  deactivating series that vanish from a full provider listing. A
  mirrored series that stops being issuable remotely stays pickable
  until then — issuance revalidates against the live API and fails
  loudly.

## Alternatives considered

- **Live Selection fed by the provider API**: rejected — an API call
  on every draft form load is slow and fragile, keys are untyped
  strings, and journal defaults stay free-text codes. The mirror
  model gives referential integrity and a home for the management UI.
- **Char field with provider-side validation only**: rejected — no
  discovery of valid series, worse UX, silent misconfiguration until
  posting.
- **Framework-owned journal series fields**: initially rejected —
  provider configurations differ (per-type pins vs a single mandatory
  set vs none). Superseded 2026-01-27: the per-type need is expressed
  by the series' own `doc_type`. The Many2many pin list was itself
  superseded: one slot per document family (invoice/credit note/
  debit note/receipt) expresses the same per-type need more simply —
  FR shares the invoice slot as the invoice-receipt alternative, and
  receipts share the sales journal with the invoices they settle —
  and removes the ambiguity a multi-pin list allowed.
- **Unified create-series contract**: rejected for now — the flows
  diverge (async AT registration, different credential prerequisites,
  per-type vs global series). Series management stays provider-side;
  a `manage_document_series` action hook was drafted and dropped as
  dead contract surface — revisit only when an adapter needs it.

## Tasks

- [x] Framework: `l10n_pt.fiscal.series` model, security, views,
      sync action
- [x] Framework: `_sync_document_series`, `_supports_document_series`
      contract methods (defaults: no-op, `False`)
- [x] Framework: `l10n_pt_doc_series_id` field + enabled compute +
      view placement and tests
- [x] FaturaCerto: `_sync_document_series`, `_supports_document_series`,
      `_resolve_series` via `remote_code`, journal pins as Many2one,
      drop `l10n_pt_faturacerto_serie`
- [x] SPECS/USAGE updates in provider and FaturaCerto modules
- [ ] FaturaCerto: series management wizard (`POST /series`,
      `/comunicar`, status polling, WSE prerequisite surfacing)
- [ ] InvoiceXpress/Moloni: adopt sync contract when their adapters
      are rebuilt; Vendus: no-op — series are store-bound and the
      journal's register already selects them
