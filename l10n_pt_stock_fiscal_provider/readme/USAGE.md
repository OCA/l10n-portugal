# Usage

- New pickings copy the provider, document type and series pin from
  their operation type; provider changes on the operation type refresh
  unissued draft pickings only.
- On the picking form, the **Portugal Fiscal Document** page shows the
  provider, derived document type, issued document id/number and the
  cancellation audit. A per-document **Document Series** pick is
  available while the picking is not done.
- Validating the picking issues the legal document on the provider;
  the provider PDF is fetched best-effort and stored on the fiscal
  document registry row.
- Analysing/cancelling: `action_cancel` voids the remote document
  before the local cancel; pickings with fiscal documents cannot be
  deleted.
- The **Fiscal Documents** smart button lists the registry rows issued
  from the picking.
