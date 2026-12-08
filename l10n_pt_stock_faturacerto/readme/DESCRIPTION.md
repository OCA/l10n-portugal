Issues FaturaCerto transport documents (guias de transporte GT/GR/GA)
for validated deliveries, on top of the stock fiscal provider bridge
and the FaturaCerto adapter.

Operation types carry the provider, the AT transport document type and
the series pin, exactly like journals do for invoices. Validating a
delivery issues the guia through ``POST /guias``; one picking can
produce several guias — the "Issue Legal Document" action on the
fiscal page issues another one at any time, and cancelling the picking
annuls every issued guia.
