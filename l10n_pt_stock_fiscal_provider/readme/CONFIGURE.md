# Configure

1. Install a legal document provider adapter (e.g. FaturaCerto) and
   configure its credentials on the company.
2. On each operation type that must issue transport documents, open
   the **Portugal Fiscal Documents** tab and set:
   - **Legal Document Provider**
   - **Legal Document Type** (GT transport, GR dispatch, GA asset
     movement, GC consignment, GD return)
   - **Document Series** (optional pin; run *Sync* on the fiscal
     series list first to mirror the provider's series)
3. Provider and document type must be set together; providers are
   only accepted on operation types of Portuguese companies.
