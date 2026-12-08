# FaturaCerto invoice provider

**Status:** in progress
**Date:** 2026-12-03
**Scope:** `l10n_pt_account_faturacerto` on Odoo 20
**Related:** `l10n_pt_account_fiscal_provider`, `docs/L10N_PT_INVOICE_API.md`
(provider survey)

## Context

Portuguese companies can select FaturaCerto to issue and print certified
sales invoices through the same framework as InvoiceXpress and Vendus.
FaturaCerto exposes the richest surface of the surveyed providers: a
full REST API covering documents, clients, articles, series,
email delivery, PDFs and Peppol (CIUS-PT) export.

API reference: `https://faturacerto.pt/documentacao/api/openapi.yaml`
(base `https://faturacerto.pt/api/v1`, sandbox
`https://sandbox.faturacerto.pt/api/v1`, Bearer auth, amounts in integer
cents, `data.*` response envelope, `referencia_externa` idempotency).

## Spec

- Thin shell: this module only implements the provider contract hooks
  with FaturaCerto API specifics (endpoints, payload mapping, auth,
  remote error handling). Business rules common to Portuguese providers
  live in `l10n_pt_account_fiscal_provider` and are reused, not
  reimplemented: the `move_type` → AT code mapping
  (`_account_move_doc_types`), series precedence
  (`_l10n_pt_doc_series_for`), the credit reason (`_l10n_pt_credit_reason`)
  and the structural credit-note checks
  (`_l10n_pt_check_credit_document`). Only FaturaCerto constraints —
  the 50-char `motivo` limit, supported currencies/types, remote-side
  validation — stay here.
- Register `faturacerto` as an adapter: extend
  `l10n_pt.fiscal.provider` (`_inherit`, `selection_add` on `code`,
  contract methods guarded by `self.code`).
  Administrators configure the API key,
  environment (sandbox/production) and optional white-label
  `empresa_id` on the company, plus the PDF IBAN pushed to the
  empresa's `pdf_iban` through `PATCH /parceiro/empresas/{id}`
  (partner tokens only — a company token sets it in the FaturaCerto
  portal). Production is refused on neutralized
  databases.
- Document types: `out_invoice` → FT, `out_refund` → NC and
  `debit_origin_id` moves → ND by default, derived and read-only on
  the form. The **Document Series** pick
  decides the remote type — picking an FR series issues an
  invoice-receipt (paid at issuance, the alternative to FT on the same
  journal *Invoice Series* slot). Debit notes always resolve to ND —
  the origin link is checked before the series pick so a stray typed
  pick cannot issue one as a plain invoice.
  no cash rounding. Non-EUR documents send `moeda` and `taxa_cambio`
  (EUR per unit at the invoice date); line prices stay in the document
  currency while the article catalog price is stored in EUR. Remote
  totals are always reported in EUR, so `_check_remote_result`
  compares them against the converted local totals with a per-line
  tolerance. Everything else is
  rejected in `_check_document_before_issue` before any network call.
- Emission (`POST /documentos`): `serie_id` resolved at issuance time —
  a series picked on the draft document wins, then the journal-pinned
  series, otherwise the newest issuable,
  non-recovery (`tipo_serie=N`, not `encerrada`) series of the type.
  Issuable means active, within its year, not AT-finalized — plus
  AT-communicated in production (the sandbox has no real AT, so
  uncommunicated series stay issuable there).
  Picks reference `l10n_pt.fiscal.series` mirror records synced from
  an unfiltered `GET /series` — every document type is mirrored and
  new mirrors start active; sync never rewrites the flag, only
  deactivating mirrors missing from the listing. The chosen
  `remote_code` must still resolve to an issuable remote series or
  posting fails before any remote document exists. The document choice
  applies to the document's own type only. `data_emissao` from
  `invoice_date`,
  `data_vencimento` from `invoice_date_due`. `cliente_id` for every
  partner: identified customers upsert via `POST /clientes` (by NIF);
  NIF-less partners — including the Consumidor Final tax ID — get a
  dedicated NIF-less client created once (`POST /clientes` without
  `nif`) and refreshed via `PATCH /clientes/{id}` on each invoice,
  since the API never deduplicates them; the remote id is stored on
  the partner's `l10n_pt_faturacerto_cliente_id` (per company) and a
  404 recreates it. This puts the partner name and address on the
  issued document.
- Lines: each product line needs exactly one PT sale percent tax in
  the fiscal space (0/4/6/9/12/13/16/22/23 %), sent as `taxa_iva`
  string. `artigo_id` is mandatory — resolved per line through
  `POST /artigos/obter-ou-criar` keyed on a stable `referencia`
  (product internal reference or a description digest), cached per
  document. Unit price goes as integer cents (VAT-backed-out when the
  tax is price-included); line discounts go as
  `desconto_percentagem`. Zero-percent lines require
  `motivo_isencao` from the tax's VAT exemption reason
  (`l10n_pt_tax_exemption_reason`, provided by `l10n_pt_account_vat`,
  AT table M; M15 and M25 are rejected as unsupported by the API).
  The API accepts only `quantidade > 0` and
  `preco_unitario_centimos >= 0` (discounts stay below 100%), so
  negative-value lines — e.g. an Odoo down-payment deduction — cannot
  be issued; the pre-flight check rejects them locally with the line
  named. Workaround: invoice the full amount and settle the deposit
  via payment reconciliation or a credit note on the deposit invoice.
- Text lines: the API has no free-text lines, so `line_note`,
  `line_section` and `line_subsection` lines with a name are issued on
  a dedicated catalog article (`referencia` `_TEXTO_`, get-or-created
  once per document, zero price, quantity 1, tax context from the
  first product line). `descricao` carries the line text; section
  headers are wrapped in `****` to read as comments. Empty text lines
  are dropped; an invoice with no product lines is rejected before any
  remote call. Credit notes only carry rectified product lines —
  text lines are not referenced.
- Idempotency: `referencia_externa = ODOO-{tx}-{payload-fingerprint}`,
  well under the 100-char cap. Identical retries replay (HTTP 200);
  changed data gets a new reference. `confirmar_hora_sistema` is
  retried once on the documented 409.
- Remote result is verified before storing: `tipo_documento`, positive
  int `id`, non-empty `numero_completo`, `data_emissao` matching the
  invoice date, and `total_liquido_centimos`/`total_centimos` matching
  `amount_untaxed`/`amount_total` (absolute values — credit notes are
  negative in Odoo). Mismatches raise and never store a link.
- Rectificativos (NC and ND): require a reason in the move's
  Reference (`ref`, ≤50 chars after stripping the wizard's
  "<name>, <reason>" prefix via the framework's
  `_l10n_pt_credit_reason`, sent as `motivo`; references left at
  the wizard default — ending at the original name with no reason —
  count as missing), a posted original
  `out_invoice` from the same company and
  customer issued through FaturaCerto. `documento_referenciado_id`
  points at the original document; each line carries
  `linha_referenciada_id` resolved by matching the Odoo note line to
  an original product line and checking it against
  `GET /documentos/{id}/linhas-retificaveis` (`quantidade_por_creditar`
  caps only NC quantities — ND adds a charge and is uncapped).
  Remote line ids are stored on invoice lines
  (`l10n_pt_doc_line_id`, provided by `l10n_pt_account_fiscal_provider`) at FT issuance for this matching.
  Debit notes come from `account_debit_note` (a hard dependency of
  `l10n_pt_account_fiscal_provider`); they can only reference
  invoices — the API's rectifiable-lines endpoint does not serve NC
  originals, so a debit note on a credit note is rejected locally.
- PDF: `GET /documentos/{id}/pdf` is cached by the framework; a fetch
  failure keeps the issued document and can be retried on Print.
- Cancellation: `_cancel_fiscal_document` reads the remote document first —
  an `estado` of `anulado` already counts as voided (idempotent
  retries) — then posts `POST /documentos/{id}/anular` with a `motivo`
  taken from the `l10n_pt_doc_cancel_reason` context (the cancel
  wizard's user input, capped at the API's 50 chars), falling back to
  "Anulado no Odoo" for non-UI callers.
  The API refuses to annul paid or rectified documents (422), which
  propagates and blocks the local cancel.
- Payment receipts (RG): inbound `account.payment`s are receipted
  when reconciliation links them to issued FT/ND invoices. Issuance
  happens in `account.partial.reconcile.create`, not `action_post` —
  the register wizard posts payments before reconciling them, so the
  settled documents and amounts only exist once the partials do. A
  provider failure rolls the whole reconciliation back. Receipt
  amounts come from the partial reconciles on the payment's
  receivable/payable lines, so partial payments receipt only the
  applied amount; FR/FS are paid at issuance and NC is a credit, so
  only FT/ND moves ever appear. A single settled document sends
  `documento_id` + `valor_centimos`; several send the `documentos[]`
  contract, which requires the company `recibo_varias_faturas`
  option. `serie_id` resolves an RG series (document pick, then the
  fiscal journal's receipt pin, then the newest issuable); `metodo`
  maps the payment method code to the SAF-T vocabulary
  (`check_printing`/`pdc` → `cheque`, `electronic` → `gateway`, cash
  journal → `numerario`, otherwise `transferencia`);
  `data_pagamento` is the payment date. `referencia_externa` follows
  the same idempotency contract as `POST /documentos`. The remote
  result is verified (`estado` `emitido`, `numero_completo`,
  `data_pagamento`, echoed `valor_centimos` when present — idempotent
  replays may return the reduced summary) and registered with
  `document_kind="receipt"`. PDF comes from `GET /recibos/{id}/pdf`
  and cancellation from `GET /recibos/{id}` +
  `POST /recibos/{id}/anular` under the same motivo rules as
  invoices. One receipt per payment: documents reconciled to the
  payment after its receipt was issued are not auto-receipted.
- Pre-flight: `account.move._post` calls the provider contract hook
  `_check_document_before_issue` for every due provider-enabled
  document before posting, so misconfigured invoices fail while still
  drafts; `_create_fiscal_document` re-checks defensively. The issuance
  environment is snapshotted on the `l10n_pt.fiscal.document` registry
  row at issuance, since PDF and cancel calls must reach the same
  FaturaCerto account even if the company setting changes later.
- HTTP layer: Bearer token, `empresa_id` in body for partner tokens on
  write endpoints and in query for reads, no redirects, 5/30 s
  timeouts, structured error messages (401/403 auth, 422 with the
  API's `errors` detail, ambiguous POST outcomes warn that the document
  may exist remotely).
- Live tests are env-gated (`faturacerto_live` tag,
  `FATURACERTO_API_KEY` required; `FATURACERTO_ENVIRONMENT`,
  `FATURACERTO_SERIE_*`, `FATURACERTO_EMPRESA_ID` optional) and exercise
  the real sandbox.

## Out of scope (follow-ups)

- FS simplified invoices, OR/PF quotes, transport
  guides (GT/GR/GA) — the contract exposes FT/FR/NC/ND/RG today. FR
  documents can carry the optional `meio_pagamento` field; it is not
  sent yet.
- Withholding tax (`retencao_taxa`/`retencao_tipo`/
  `retencao_centimos` — not implemented yet), price tables, recurring
  invoices, webhooks, CIUS-PT (Peppol) delivery, talão (receipt tape).
- Foreign-currency payment receipts: `POST /recibos` has no
  `moeda`/`taxa_cambio`, so RG issuance stays EUR-only.
- Per-line `correcao_preco` credit notes (price corrections without
  returning units).

## Tasks

- [x] Scaffold addon, provider contract implementation, views
- [x] Mocked test suite + env-gated sandbox live test
- [x] readme/ + generated README.rst
- [x] Run test suite on Odoo 20, lint (pre-commit)
- [ ] Sandbox live run once `FATURACERTO_API_KEY` is available
