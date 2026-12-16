**Using the invoice form**

1. Create a customer invoice or credit note in a sales journal with a
   configured provider. The document type is derived from the Odoo
   document and the picked series — it is shown read-only. The
   **Document Series** picker appears when the journal has a provider
   set (or a series was previously picked) and only offers series of
   the document's family: invoices take FT and FR (invoice-receipt)
   series, other types only their own; untyped series are always
   accepted. Picking a typed series decides the document type — an FR
   series turns the invoice into an invoice-receipt. The journal's
   series pin prefills the picker on new drafts. Confirming requires a
   series when the journal's provider issues documents — pick one
   before confirming.
2. Confirm the document. Odoo asks the provider to issue it when the
   invoice actually posts, not when an invoice is scheduled. Once the
   invoice is linked to a legal document, it cannot be reset to draft.
3. Use **Print** to open the official document. Odoo first tries the
   provider's PDF, fetching and storing it when needed; when no PDF
   can be produced it falls back to any stored invoice PDF. The stored
   PDF is the invoice's reference document for the standard
   **Send & Print** flow.
4. **Cancel** an issued invoice to void the legal document on the
   provider ("anular") before Odoo cancels the move locally. A
   provider that cannot void documents, or a missing adapter, blocks
   the cancellation. Cancelled documents cannot be reset to draft or
   reconfirmed; issue a credit note instead. The cancel wizard asks
   for the reason sent to the provider; the invoice's **Portugal
   Fiscal Document** tab then shows the reason, who cancelled and
   when.

For posted invoices issued through a provider, Odoo uses the provider's
PDF for printing and sending. The PDF is fetched when the document is
issued and on demand through **Print**; printing or downloading
before it is stored reports that it has not been retrieved yet. When
**Send & Print** has no stored PDF but the provider offers a link, the
email carries that link instead of a PDF attachment. Posted customer
invoices on Portuguese journals without a provider print as proforma
invoices.

**Implementing a provider**

Add `l10n_pt_account_fiscal_provider` to your addon's dependencies. Extend
`l10n_pt.fiscal.provider` with `_inherit` (no `_name` — adapters share the
provider model, like `payment.provider`), declare your code on the `code`
selection and register the provider record — typically from the addon's
`post_init_hook`:

```python
def _archive_my_providers(records):
    records.sudo().write({"active": False})


class L10nPtFiscalProviderMine(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    code = fields.Selection(
        selection_add=[("my_code", "My Provider")],
        # Required selection fields need an ondelete policy; archiving
        # keeps history when the adapter is uninstalled.
        ondelete={"my_code": _archive_my_providers},
    )


def post_init_hook(env):
    env["l10n_pt.fiscal.provider"]._register_provider("my_code")
```

Registration creates or reactivates the durable `l10n_pt.fiscal.provider`
row named after the selection label. The journal selector lists only
active records; uninstalling the adapter archives its rows through the
`ondelete` policy, while reinstalling restores them through the post-init
registration. Provider records survive adapter uninstallation: issued
documents keep their provider link and cached PDFs remain printable,
while posting a new document for a removed provider is blocked until the
adapter is reinstalled.

Implement the provider contract on the same model. Every override must be
guarded by `self.code` so records of other providers keep the defaults:

```python
def _is_available(self, journal):
    if self.code != "my_code":
        return super()._is_available(journal)
    ...
```

- `_is_available(journal)`: check the company and journal configuration
  needed to issue documents.
- `_get_document_type(document)`: return the provider's document type
  code for the record. For `account.move` sources the common
  `move_type` → AT code mapping is `_account_move_doc_types`
  (`out_invoice` → FT, `out_refund` → NC); return the subset the
  provider issues or override for other mappings.
- `_create_fiscal_document(document)`: create and finalize the legal document.
  Record the result through the mixin's `_l10n_pt_store_document(remote_id,
  number, extra=None)`, the only sanctioned write path for
  `l10n_pt_doc_id` and `l10n_pt_doc_number`. The provider document link
  belongs on the fiscal document registry row (`preview_url`), passed in
  the registration `vals`.

Optional methods cover PDF retrieval (`_get_fiscal_document_pdf(document)`,
returning bytes or `None`),
cancellation (`_cancel_fiscal_document(document)`, which must be idempotent —
the default refuses so providers that cannot void documents block local
cancels; `_cancel_fiscal_document_row(fiscal_document)` is the optional
per-document variant behind the registry's **Cancel Legal Document**
action, for sources that can issue several documents), document series
(`_supports_document_series(document)` and
`_sync_document_series()`).

`account.move` already uses `l10n_pt.fiscal.provider.mixin`. The
mixin supplies the `l10n_pt_doc_*` fields and the document actions:
`l10n_pt_create_document()`. The sales posting flow calls the creation
action for eligible moves without a provider document ID; provider
addons should not create a second document from their own posting hook.

Adapters are thin shells: they implement the contract hooks with
provider-API specifics only (endpoints, payload mapping, auth, remote
error handling). Business rules common to Portuguese providers live in
this module as mixin helpers the adapter calls:

- `_l10n_pt_doc_series_for(doc_type)`: local series resolution —
  document pick over journal pin, stale provider picks discarded.
- `_l10n_pt_credit_reason()`: the credit-note reason carried by `ref`
  (the reversal wizard embeds it as "Reversal of: <name>, <reason>").
- `_l10n_pt_check_credit_document()`: structural credit-note rules —
  posted `out_invoice` original, same provider, same company and
  customer, original already issued.

Provider-specific constraints stay in the adapter: whether a reason is
required, its length limit, supported currencies/document types, and
any remote-side validation.
