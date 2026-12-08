- Validating a delivery (`button_validate`) issues the guia
  automatically when the operation type is configured — the same
  all-or-nothing ordering as invoice posting: a provider failure rolls
  the validation back.
- The *Issue Legal Document* button on the fiscal page issues another
  guia for an already validated picking — for deliveries validated
  before the provider was configured, or when a second transport
  document is needed. Each call consumes a new document number.
- Cancelling the picking annuls every issued guia remotely
  (`POST /guias/{id}/anular`) before the local cancel; the fiscal
  registry rows keep the audit trail.
- The certified PDF is fetched from `GET /guias/{id}/pdf` and stored on
  the fiscal document registry row; the *Fiscal Documents* smart
  button lists every guia issued for the picking.
