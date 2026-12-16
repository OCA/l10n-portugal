# Usage

- New pickings copy the provider, document type and series pin from
  their operation type; provider changes on the operation type refresh
  unissued draft pickings only.
- On the picking form, the **Portugal Fiscal Document** page shows the
  provider, derived document type, issued document id/number, the
  **Legal Document Date** and the cancellation audit. A per-document
  **Document Series** pick is available while the picking is not done.
- Validating the picking issues the legal document on the provider;
  the provider PDF is fetched best-effort and stored on the fiscal
  document registry row.
- **Print** on a validated picking serves the certified provider PDF —
  the stored copy, or a fresh fetch stored on first print; pickings
  without an issued document keep the native delivery slip.
- A done picking without a document — or one needing an additional
  one — gets it through **New Legal Transport Document** at the end of
  the Document group (asks for confirmation) or the same-named Action
  menu entry, which also covers bulk issuance from the list.
- Analysing/cancelling: `action_cancel` voids the remote document
  before the local cancel; pickings with fiscal documents cannot be
  deleted. Individual documents are annulled per registry row —
  **Fiscal Documents → Cancel Legal Document** — which asks for the
  cancellation reason sent to the provider.
- The **Fiscal Documents** smart button lists the registry rows issued
  from the picking.
