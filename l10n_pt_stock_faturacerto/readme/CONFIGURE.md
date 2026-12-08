Configure the FaturaCerto API key, environment and company on the
company settings (see *Portugal - FaturaCerto Invoicing*). Then, on the
operation type (e.g. *Delivery Orders*), open the *Portugal Fiscal*
tab and set:

- **Legal Document Provider**: *FaturaCerto*
- **Document Type**: the AT transport code — `GT` (transporte de
  bens), `GR` (remessa) or `GA` (movimentação de ativos próprios; no
  customer is sent, the recipient is the company itself)
- **Document Series** (optional): the fiscal series pin; a series
  picked on the picking wins over it

On the picking, the *Portugal Fiscal Document* page shows the issued
guia number and its fiscal registry rows. *License Plate* is sent as
the vehicle registration (`matricula`) of the transport communication.
