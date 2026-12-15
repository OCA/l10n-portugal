import json
from unittest.mock import Mock


def mock_response(json, status_code=200):
    """Create a mock HTTP response with the given JSON data and status code."""
    response = Mock()
    response.json.return_value = json
    response.text = str(json)
    response.status_code = status_code
    return response


# Endpoint fragment -> (response wrapper key, document id, sequence number).
# Ordered by specificity: "vat_moss_invoices" and "invoice_receipts" must
# match before the plain "invoices"/"receipts" fragments they contain.
_DOC_TYPES = [
    ("vat_moss_credit_notes", "vat_moss_credit_note", 87654321, "MYSEQ/456"),
    ("vat_moss_invoices", "vat_moss_invoice", 12345678, "MYSEQ/123"),
    ("invoice_receipts", "invoice_receipt", 12345678, "MYSEQ/123"),
    ("debit_notes", "debit_note", 87654321, "MYSEQ/456"),
    ("transports", "transport", 12345678, "MYSEQ/123"),
    ("shippings", "shipping", 12345678, "MYSEQ/123"),
    ("devolutions", "devolution", 12345678, "MYSEQ/123"),
    ("receipts", "receipt", 23456789, "MYSEQ/7"),
    ("invoices", "invoice", 12345678, "MYSEQ/123"),
]


PDF_URL = "https://invoicexpress-documents-pdfs.s3.eu-west-1.amazonaws.com/documents/receipt.pdf?X-Amz-Signature=fixture"


def mock_request_side_effect(method, url, **kwargs):
    """
    Mock side effect for InvoiceXpress API requests.
    Returns appropriate mock responses for different endpoints.
    """
    if "api/pdf/" in url and method == "GET":
        return mock_response({"output": {"pdfUrl": PDF_URL}}, status_code=200)
    if "api/v3/accounts" in url and method == "GET":
        return mock_response(
            {"account": {"id": 89310, "fiscal_id": "516094564", "state": "active"}},
            status_code=200,
        )
    if "taxes.json" in url:
        return mock_response(
            {"taxes": [{"id": 1, "name": "IVA23", "rate": 23}]},
            status_code=200,
        )
    if "clients/find-by-code" in url or "clients.json" in url and method == "POST":
        return mock_response(
            {"client": {"id": 999, "fiscal_id": "500000000", "name": "Customer A"}},
            status_code=200,
        )
    if "partial_payments.json" in url and method == "POST":
        # The receipt id derives from the liquidated document id in the
        # URL, so receipts of different invoices never share a remote id.
        doc_id = int(url.split("documents/")[1].split("/")[0])
        return mock_response(
            {
                "receipt": {
                    "id": doc_id + 20000000,
                    "inverted_sequence_number": f"MYSEQ/{doc_id % 1000}",
                    "permalink": "https://web.invoicexpress.com/documents/receipt-token",
                }
            },
            status_code=201,
        )
    if method == "POST" or (method == "PUT" and "change-state.json" in url):
        return _document_response(method, url, kwargs)
    return mock_response({}, status_code=200)


def _document_response(method, url, kwargs):
    """Document creation and change-state responses share the same shape:
    the wrapper key and sequence number of the document type in the URL.
    Created documents derive their id from the request's proprietary_uid,
    so two documents never share a remote id."""
    for fragment, key, doc_id, seq in _DOC_TYPES:
        if fragment in url:
            if method == "POST":
                uid = json.loads(kwargs.get("data") or "{}").get("proprietary_uid", "")
                if uid.startswith("ODOO-") and uid[5:].isdigit():
                    doc_id = 10000000 + int(uid[5:])
            values = {"id": doc_id, "inverted_sequence_number": seq}
            if key == "receipt" and method == "PUT":
                values["status"] = "canceled"
            status = 201 if key == "receipt" and method == "POST" else 200
            return mock_response({key: values}, status_code=status)
    if method == "PUT":
        return mock_response(
            {
                "invoice_receipt": {
                    "id": 12345678,
                    "inverted_sequence_number": "MYSEQ/123",
                }
            },
            status_code=200,
        )
    return mock_response({}, status_code=200)
