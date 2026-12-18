# Sale downpayment credit notes — spec

**Status:** in progress
**Date:** 2026-12-18
**Scope:** `l10n_pt_sale_downpayment`

## Context

Odoo applies sales down payments as negative lines on the final invoice.
Portuguese fiscal documents should instead credit the original advance
invoice with a real credit note. The final invoice must explain that credit
to the customer and, when emailed, include the credit note PDFs.

## Spec

### Credit note creation

- Creating a final invoice that consumes down payments removes the negative
  down payment deduction lines.
- Each consumed advance invoice is reversed by one credit note.
- An existing active unassigned reversal is reused instead of crediting
  the same advance twice. An active reversal already linked to another
  final invoice blocks invoicing the sales order again until the old
  document flow is cancelled.
- The credit note is linked to the final invoice consuming the advance.
- The standard "Down Payments" section is left untouched, even when the
  removal of the deduction lines leaves it empty. Removing or resequencing
  invoice content was rejected as unnecessary complexity.

### Posting and reconciliation

- A final invoice cannot be posted while linked advance credit notes are
  still draft. The user is first asked to confirm them.
- There is no supported validation path that bypasses credit note issuance.
- A linked advance credit note cannot be cancelled or deleted while the
  final invoice consuming it is active.
- Cancelling the final invoice releases that restriction. The linked
  credit note remains assigned to the cancelled invoice. To invoice the
  sales order again, cancel that credit note first; the replacement final
  invoice then gets a new credit note.
- An active credit note is never transferred from one final invoice to
  another.
- A legacy or inconsistent invoice linked to an already-cancelled credit
  note cannot be validated in that state.
- Posting a linked credit note reconciles it with the final invoice.
- The automatic reconciliation with the reversed advance invoice is removed.
- Payments already made on the advance invoice are preserved.

### Customer-facing advance note

- No explanatory note is needed while the final invoice is draft.
- When the final invoice is validated, all non-cancelled linked credit
  notes must already be posted in the normal workflow.
- Validation then creates one note on the final invoice before the invoice
  is posted.
- The note states the total credited amount, the advance invoice numbers,
  the credit note numbers, and the remaining open amount.
- The note is written in the customer language, falling back to the user's
  language when the customer has none.
- One credit note uses singular wording. Several credit notes use plural
  wording.
- The note is appended as a normal invoice note line. No custom sequencing
  or line reordering is needed.
- Revalidating an invoice reset to draft refreshes the generated note
  instead of duplicating it.

### Email document package

- Emailing a posted final invoice includes the invoice PDF and the PDF of
  every posted linked credit note as separate attachments.
- Existing stored PDFs are reused.
- Provider-certified documents use the provider PDF.
- Other documents render and store the standard Odoo PDF when emailed.
- If a credit note PDF cannot be obtained, the invoice email is not sent.
- The fallback/proforma sending path must not bypass this rule.

## Alternatives considered

### Create a provisional note when the final invoice is drafted

Rejected. The credit note number is not known yet, so the note must later
be rewritten. That requires update hooks and migration heuristics throughout
the draft lifecycle. Customers never see draft invoices, so the provisional
note has no legal value.

### Allow validation before the credit note is issued

Rejected. A posted final invoice cannot later gain the required note naming
the credit note number. Reconciling a later credit note is useful as a
repair mechanism, but it is not an acceptable normal lifecycle.

### Transfer a credit note from a cancelled invoice to its replacement

Rejected. The cancelled invoice can be reset to draft in Odoo, so moving
the only link would leave no durable evidence that it ever consumed the
advance. Keeping the credit note linked makes the old invoice a safe dead
end; cancelling that credit note and issuing a new one for the replacement
is a smaller and clearer lifecycle.

### Identify the generated note by text or position

Rejected. Note text is translatable and editable, and users can move or add
invoice lines. A hidden boolean marker is the smallest explicit identity.
It is only used to refresh the generated note if validation is repeated.

### Render the note only in the invoice report

Rejected. The text would not be visible or editable in the invoice form,
and the logic would move into a report template. A real note line is
simpler for users to inspect.

### Merge the credit note PDF into the invoice PDF

Rejected. The invoice and credit note are independent certified documents.
A merged PDF creates a third composite artifact and obscures their separate
document identities.

## Tasks

- [x] Create credit notes instead of negative deduction lines.
- [x] Reconcile credit notes with final invoices.
- [x] Require credit note confirmation before posting final invoices.
- [x] Attach credit note PDFs to final invoice emails.
- [x] Block incomplete email document packages.
- [x] Simplify the customer-facing note lifecycle.
- [x] Protect linked credit notes from cancellation and deletion.
- [x] Keep replacement invoices from taking credit notes linked to another invoice.
- [x] Remove the validation bypass for unissued credit notes.
- [x] Write the customer-facing note in the customer language.
