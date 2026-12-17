1. On a quotation or order, open **Portugal Fiscal Document**. The document
   type follows the report being printed: the quotation report issues an OR
   on draft or sent quotations and an NE on confirmed orders, while the
   pro-forma report issues a PF. Printing a report issues the matching
   document when none exists and serves its certified PDF; reprinting an
   unchanged order reuses the stored document.
2. When the order changes after issuance, printing issues a new document
   version automatically. To publish a new version without printing, select
   **Issue Fiscal Document** in the header and confirm; every call consumes
   a new provider
   document number. The **Fiscal Documents** smart button lists issued and
   annulled documents. Open a row to preview the provider PDF or follow the
   provider link, when available. If the PDF is not ready yet, use
   **Retry Fiscal PDF** on the active document.
3. To annul an active document, open its row, select **Annul Fiscal Document**,
   and enter a reason. This uses the provider that issued the document, even
   if the company no longer selects that provider. It does not cancel the
   order. The reason, user, and time of annulment are shown on that document's
   row.

4. Sending a pro-forma is a two-step flow when a provider is configured:
   **Issue Proforma** first creates the PF fiscal document, and only then is
   **Send PRO FORMA Invoice** available. Editing the order after issuance
   invalidates the pro-forma, and a new one must be issued before sending.
5. Issuing a document posts an internal note on the order chatter with the
   provider PDF attached, so the fiscal history is visible where the team
   already works.

Annul any active fiscal documents before cancelling an order. Orders with
fiscal history cannot be deleted.
