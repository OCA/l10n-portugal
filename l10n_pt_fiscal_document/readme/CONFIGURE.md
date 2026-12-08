This module stores provider-reported fiscal documents and has no
configuration of its own. Provider bridges (such as
`l10n_pt_account_fiscal_provider`) register documents through it.

## Provider contract

The registry is provider-agnostic: it stores what providers report.
Issuance orchestration lives in the bridge modules — currently
`l10n_pt_account_fiscal_provider`, which depends on this module and
adds the provider contract plus the `account.move`/`account.payment`
orchestrators. Provider modules extend `l10n_pt.fiscal.provider`
itself (`_inherit`, `selection_add` on `code`, contract methods
guarded by `self.code`), resolved per source document via
`l10n_pt_doc_provider_id`.

Future bridges (`l10n_pt_stock_fiscal_provider`,
`l10n_pt_sale_fiscal_provider`) extend the same pattern: apply
`l10n_pt.fiscal.provider.mixin` to their source model, add a provider
pointer, and call the provider contract from their lifecycle
triggers. Each bridge also extends `_select_related_ref_models` with
the additional source models it orchestrates.

### Registration vals

`_register_document(vals, source=...)` is idempotent on
`(provider, company_id, doc_type, remote_id)` — a replay returns the
stored row unchanged. Providers call it with:

- `provider` — the provider code;
- `company_id`, `doc_type` — an AT document-type code from
  `_selection_l10n_pt_doc_type` (providers/localizations may extend
  the selection);
- `document_kind` — the normalized family (`invoice`, `receipt`,
  `transport`, `commercial`, `other`) so consumers filter without
  knowing the provider's `doc_type` vocabulary;
- `remote_id`, `name` (document number), `atcud`, `date`,
  `amount_total`, `currency_id`, `environment` — mirrored from the
  provider response;
- `state` — the local lifecycle: `done` or `cancel`, mapped from the
  remote `estado` at registration time;
- `referencia_externa` — the idempotency key sent at issuance;
- `pdf_attachment_id` — link the PDF `ir.attachment` (reuse the one
  already cached on the source document, e.g. through
  `_l10n_pt_ensure_document_pdf()`; the registry stores no binaries);
- `preview_url` — external URL of the document on the provider side,
  used as fallback when no PDF was downloaded.

`related_ref` is owned by the registry: pass `source=<the Odoo
document>` and never `related_ref` in `vals`. Without `source`, the
registry resolves the link itself by matching `l10n_pt_doc_id` on the
candidate models listed by `_select_related_ref_models`.

### Registry obligations for providers

- **Register after issuance**: call `_register_document` once the
  provider confirms the document exists remotely. `remote_id` is
  required — a row means "this fiscal document exists remotely".
- **Mirror annulment**: when the provider voids a document, flip the
  linked registry row to `cancel` (e.g. via `action_cancel()`) so the
  registry keeps mirroring remote state.
- **Stay strict**: raise `UserError` when issuance or voiding fails —
  the orchestrator relies on failure aborting the transition, never
  on partial local state.
