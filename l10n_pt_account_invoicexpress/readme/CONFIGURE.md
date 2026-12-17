## Set up InvoiceXpress

InvoiceXpress is a paid certified-invoicing service. Before connecting
Odoo, prepare the account using the official
[InvoiceXpress API setup tutorial](https://invoicexpress.com/faqs/api/utilizar/)
(Portuguese):

- In the InvoiceXpress account, verify the company name, address and
  Portuguese NIF match the Odoo company.
- Set up the invoice series following the official
  [series setup guide](https://invoicexpress.com/blog/series-de-faturacao-o-que-sao-e-como-comunicar/)
  and confirm the proper series and defaults for each document type,
  including AT registration where applicable. Odoo does not configure
  or send a series — it uses the account's defaults.
- Confirm the AT communication method with your accountant using the
  [AT communication guide](https://invoicexpress.com/faqs/at/comunicacao-documentos/).
- Generate an API key under **Conta > Integrações > API > Gerar
  chave** in the InvoiceXpress web app.
- Note the account name: it is the subdomain before
  `.app.invoicexpress.com` — do not copy the whole URL. Keep the API
  key private.

## Connect an Odoo company

1. Switch to the Portuguese company that issues the documents.
2. As an accounting administrator, open **Settings** and locate
   **Portugal Certified Invoicing**. Under **InvoiceXpress API**, fill
   in **Account Name** and **API Key**, then save.

Each Odoo company maps to one InvoiceXpress account. Do not change the
account name on a company that already issued invoices.

Two company options are enabled by default in the same Settings section:

- **Automatic Receipts** issues an InvoiceXpress receipt when an inbound
  payment reconciles an issued InvoiceXpress invoice. Disable it when
  receipts should not be created automatically.
- **Sync Email and Phone** includes the customer's email and phone number
  in InvoiceXpress contact synchronization. Disable it when unclean local
  contact data makes InvoiceXpress reject customer creation or updates.

## Connect an Odoo sales journal

1. As an accounting administrator, open **Accounting > Configuration**.
   Under **Accounting**, select **Journals** and open the sales journal.
2. Select **InvoiceXpress** in **Legal Document Provider**, then fill in
   **InvoiceXpress Doc Type** (Invoice, Invoice Receipt or Simplified
   Invoice). The journal reuses the company's InvoiceXpress credentials
   configured in Settings.

## Before going live

- Test posting from a disposable Odoo database connected to an
  InvoiceXpress sandbox, not a production account.
- Verify the remote document number and that **Print** shows the
  certified InvoiceXpress PDF.
- Send invoices with the standard Odoo **Send & Print** action; it uses
  the stored certified PDF.
