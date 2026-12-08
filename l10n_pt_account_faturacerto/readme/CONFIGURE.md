1. In FaturaCerto, create the company (or, for a white-label partner
   token, the sub-companies), the document series (FT, FR and NC),
   communicate them to the AT and wait until
   they are active. Series are annual: plan for a new series each year.
2. Fill in the FaturaCerto credentials — either on the company form
   (**Settings > Companies > FaturaCerto** tab, system administrators
   only) or under **Settings > Invoicing > Portugal Certified
   Invoicing > FaturaCerto API**:
   - **FaturaCerto API Key** — the bearer token of the company, or of
     the white-label partner. Never shown in logs or messages.
   - **FaturaCerto Environment** — *Sandbox* (default) points to
     `sandbox.faturacerto.pt`; *Production* points to
     `faturacerto.pt`. Production issuance is final: issued documents
     cannot be rolled back from Odoo.
   - **FaturaCerto Company ID** — only for white-label partner tokens:
     the FaturaCerto company this Odoo company maps to. Leave empty
     with a company token (developer mode only).
   - **Log API requests** — writes every FaturaCerto request and
     response to the server log (Settings → Technical → Logs) for
     debugging.
   - **PDF IBAN** — the IBAN printed for payment on issued FT/ND
     PDFs. Press **Sync PDF Settings** to push it to FaturaCerto;
     this requires a white-label partner token and the Company ID.
     With a company token, set the IBAN in the FaturaCerto portal
     instead.
3. Sync the document series — press **Sync Document Series** in the
   same settings block or **Sync** under **Invoicing > Configuration >
   Portugal Document Series** — so Odoo mirrors every series
   FaturaCerto knows about, of all document types. Issuability
   (active, communicated in production, not closed) is verified
   against the live API at issuance. Then go to
   **Accounting > Configuration > Journals**, open
   a Portuguese sales journal and select **FaturaCerto** as the *Legal
   Document Provider*. Optionally pin the default series per document
   family on the sales journal (**Invoice Series** — FT or FR,
   **Credit Note Series**, **Debit Note Series**, **Receipt Series**
   — receipts issued for payments settling that journal's invoices
   follow its series family). Bank journals also accept a **Receipt
   Series**, used as the fallback for payments unrelated to any
   invoice. When empty, the newest issuable series of the type is
   resolved at issuance time.
4. The journal must belong to a Portuguese company (`PT` fiscal
   country). Invoices may be issued in a foreign currency — `moeda`
   and `taxa_cambio` are sent automatically — but payment receipts
   still require EUR payments. Posting is blocked — before any
   network call — when the configuration is incomplete or the invoice
   is unsupported.
5. If you invoice exempt lines, open each zero-percent Portuguese sales
   tax (**Invoicing > Configuration > Taxes**) and pick the matching
   **FaturaCerto VAT Exemption Code** (AT table M) on its *FaturaCerto*
   group. The field only appears for Portuguese sale taxes at 0%.
