# FaturaCerto transport documents — spec

**Status:** draft
**Date:** 2026-12-09
**Scope:** `l10n_pt_stock_faturacerto` — FaturaCerto adapter support
for `stock.picking` transport documents.
**Related:** `l10n_pt_stock_fiscal_provider/readme/SPECS.md` (stock
bridge), `l10n_pt_account_faturacerto/readme/SPECS.md` (invoice
adapter), FaturaCerto OpenAPI (`/guias` endpoints).

## Context

The stock bridge reserves this module as the first real provider for
guias de transporte. FaturaCerto exposes `POST /guias` (GT/GR/GA —
GC retired), `GET /guias/{id}`, `GET /guias/{id}/pdf`,
`POST /guias/{id}/anular`, plus communication endpoints
(`/comunicar`, `/contingencia`, `/faturar`) that stay out of scope.

## Spec

### Provider contract for stock sources

- `_is_available` accepts `stock.picking.type`: PT fiscal country plus
  the company API key. The document-type check happens at issuance —
  an operation type configured with a non-transport code fails with a
  clear error instead of silently disabling the provider.
- `_get_document_type` resolves the AT transport code: a typed series
  pick wins (GT/GR/GA only), then the operation type's
  `l10n_pt_doc_type`; anything else returns False.
- `_create_fiscal_document` on a `stock.picking` issues through
  `POST /guias` and registers `document_kind="transport"` rows. Every
  call issues a NEW remote document — one picking can produce several
  guias. `referencia_externa` is
  `ODOO-{tx}-{seq}-{fingerprint}` where `seq` is the picking's registry
  row count + 1: an ambiguous retry replays the same reference while a
  deliberate reissue gets a fresh one.
- `_l10n_pt_store_document(..., additional=True)` (new mixin
  parameter) moves the picking's `l10n_pt_doc_id`/`number` pointer to
  the newest guia; earlier documents stay reachable through the
  registry rows.
- `action_l10n_pt_issue_document` on `stock.picking` (bridge) is the
  manual issuance path: done pickings only, same pre-flight as
  `button_validate` plus the provider's `_check_document_before_issue`.
- `_cancel_fiscal_document` on a picking annuls EVERY `done` registry
  row through `POST /guias/{id}/anular` (idempotent on `estado =
  anulado`), then mirrors each row to `cancel` — remote-first ordering
  identical to the account flow. It runs from the bridge's
  `action_l10n_pt_cancel_documents`: a validated picking can never be
  cancelled in stock, and the bridge's `action_cancel` refuses done
  pickings before any remote call.
- `_remote_document_base` maps `stock.picking` to `guias`, so PDF
  fetch (`GET /guias/{id}/pdf`) and cancel share the collection
  dispatch with `documentos`/`recibos`.

### Payload (`EmitirGuia`)

- `serie_id` via the shared `_resolve_series` (document pick →
  operation-type pin → newest issuable non-recovery series).
- `movimento_inicio`: `date_done` (fallback `scheduled_date`) as ISO
  date-time in Europe/Lisbon — stored datetimes are UTC.
- `data_emissao`: the picking's done/scheduled date.
- `cliente_id`: upserted through the invoice client flow
  (`_prepare_document_client` now resolves the commercial partner
  through `partner.commercial_partner_id` for non-account sources).
  Skipped entirely for GA (own-asset movement: the recipient is the
  company).
- `origem`/`destino`: `Endereco` built from the company partner and
  the picking partner (fallback company for GA/empty partner).
- `matricula`: the picking's `l10n_pt_doc_license_plate` (field owned
  by `l10n_pt_stock_fiscal_provider` — the AT vehicle id is provider-
  agnostic), sent to the AT transport communication.
- `linhas`: one per done `stock.move.line` (`quantity_product_uom >
  0`). Guias are unvalued like the InvoiceXpress prior art —
  `preco_unitario_centimos` is 0 and `/guias/{id}/faturar` later
  prices lines from the catalog. `artigo_id` is get-or-created as
  `tipo="mercadoria"` (service products are rejected in pre-issue
  checks). `taxa_iva` resolves sale order line tax → product sale tax
  → company default sale tax, validated by the shared
  `_tax_rate_code`; zero-rated lines carry `motivo_isencao` from the
  tax's exemption reason.
- Idempotency: `confirmar_hora_sistema` retry on 409 (`guias` added
  to `CONFIRM_409_PATHS`).

### Remote result verification

`_check_remote_guia` verifies `tipo_documento`, positive int `id`,
non-empty `numero_completo` and `data_emissao` echo. Totals are only
checked when the payload carries prices — unvalued guias may be
priced from the catalog remotely.

## Non-goals (follow-ups)

- AT communication lifecycle (`/comunicar`, `/contingencia`,
  `por_regularizar`, talão de circulação), `/guias/{id}/faturar`,
  recovery-series emission (`recuperacao_tipo`), transportador block,
  due date (`l10npt_transport_doc_due_date` equivalent).
- Email delivery of the guia, (re)print-triggered issuance.

## Tasks

- [x] Provider contract for `stock.picking`/`stock.picking.type`
- [x] `POST /guias` issuance + registry `transport` rows
- [x] Multi-guia per picking: `additional` store, manual issue action,
      multi-document cancel
- [x] License plate → `matricula`
- [ ] AT communication endpoints and `/faturar`
- [ ] Live sandbox run once `FATURACERTO_API_KEY` is available
