-- disable InvoiceXpress connection
UPDATE res_company
   SET invoicexpress_api_key = NULL
 WHERE invoicexpress_api_key IS NOT NULL;
