-- disable InvoiceXpress connection
UPDATE res_company
   SET invoicexpress_api_key = NULL,
       invoicexpress_account_name = NULL
 WHERE invoicexpress_api_key IS NOT NULL
    OR invoicexpress_account_name IS NOT NULL;
