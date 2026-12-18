# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import json
import re
import sys
from functools import partial
from io import BytesIO
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from requests.exceptions import ConnectionError as RequestConnectionError

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged
from odoo.tools.pdf import PdfFileWriter

API_HOST = "sales-test.app.invoicexpress.com"
PREVIEW_URL = "https://web.invoicexpress.com/documents/estimate-token"
PDF_URL = (
    "https://invoicexpress-documents-pdfs.s3.eu-west-1.amazonaws.com"
    "/documents/42.pdf?X-Amz-Signature=fixture"
)
CLIENT_ID = 10
CLIENT_VAT = "PT501442510"


@tagged("post_install", "-at_install")
@patch("requests.request")
class TestSaleInvoiceXpress(TransactionCase):
    def setUp(self):
        super().setUp()
        provider_module = sys.modules[
            "odoo.addons.l10n_pt_sale_invoicexpress.models.fiscal_provider"
        ]
        self.enterContext(patch.object(provider_module, "_PDF_RETRY_DELAY", 0))

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        portugal = cls.env.ref("base.pt")
        cls.provider = cls.env["l10n_pt.fiscal.provider"].search(
            [("code", "=", "invoicexpress")]
        )
        company.write(
            {
                "country_id": portugal.id,
                "account_fiscal_country_id": portugal.id,
                "invoicexpress_account_name": "sales-test",
                "invoicexpress_api_key": "fixture-key",
                "l10n_pt_sale_provider_id": cls.provider.id,
            }
        )
        cls.partner, cls.invoice_address = cls.env["res.partner"].create(
            [
                {
                    "name": "Order Customer",
                    "country_id": portugal.id,
                    "vat": CLIENT_VAT,
                },
                {
                    "name": "Invoice Contact",
                    "type": "invoice",
                    "street": "Invoice Street 23",
                    "country_id": portugal.id,
                },
            ]
        )
        cls.invoice_address.parent_id = cls.partner
        cls.pricelist = cls.env["product.pricelist"].create(
            {"name": "Fiscal order EUR", "currency_id": cls.env.ref("base.EUR").id}
        )
        cls.tax_group = cls.env["account.tax.group"].create(
            {
                "name": "Test Portuguese VAT",
                "company_id": company.id,
                "country_id": portugal.id,
                "l10n_pt_tax_region": "PT",
                "l10n_pt_tax_category": "N",
            }
        )
        cls.vat = cls._tax("IVA23", 23, price_include_override="tax_included")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Estimate Service",
                "type": "service",
                "list_price": 123,
                "taxes_id": [Command.set(cls.vat.ids)],
            }
        )
        cls.documents = cls.env["l10n_pt.fiscal.document"]

    def test_issue_quote_and_proforma(self, request):
        """One sale can issue OR and PF via their distinct v2 estimate endpoints."""
        order = self._order()
        self.assertIn(order.currency_id.round(order.amount_total), (269.06, 269.07))
        request.side_effect = partial(self._respond, draft_total=order.amount_total)
        references = set()
        client_codes = set()
        for doc_type, endpoint, remote_id in (
            ("OR", "quotes", 42),
            ("PF", "proformas", 43),
        ):
            with self.subTest(document_type=doc_type):
                request.reset_mock()
                if doc_type == "PF":
                    order.action_confirm()
                    request.assert_not_called()
                    order.action_l10n_pt_issue_proforma()
                else:
                    order.action_l10n_pt_issue_document()

                estimate_calls = self._estimate_changes(request)
                self.assertEqual(
                    [(method, path) for method, path, _payload in estimate_calls],
                    [
                        ("POST", f"/{endpoint}.json"),
                        ("PUT", f"/{endpoint}/{remote_id}/change-state.json"),
                    ],
                )
                # InvoiceXpress v2 keys bodies and responses by the
                # estimate type: quote on /quotes, proforma on /proformas.
                root = endpoint[:-1]
                create_body, finalize_body = [call[2] for call in estimate_calls]
                self.assertEqual(set(create_body), {root})
                self.assertEqual(set(finalize_body), {root})
                self.assertEqual(finalize_body[root]["state"], "finalized")
                estimate = create_body[root]
                reference = estimate["reference"]
                self.assertEqual(reference, f"{order.name} / CUST-PO-1")
                references.add(reference)
                self.assertEqual(estimate["client"], {"id": CLIENT_ID})
                [client] = [
                    self._body(call.kwargs)["client"]
                    for call in request.call_args_list
                    if call.args[0] == "POST"
                    and urlsplit(call.args[1]).path == "/clients.json"
                ]
                [lookup_code] = [
                    call.kwargs["params"]["client_code"]
                    for call in request.call_args_list
                    if call.args[0] == "GET"
                    and urlsplit(call.args[1]).path == "/clients/find-by-code.json"
                ]
                self.assertTrue(lookup_code)
                self.assertEqual(client["code"], lookup_code)
                self.assertEqual(client["address"], self.invoice_address.street)
                client_codes.add(lookup_code)
                [item] = estimate["items"]
                self.assertEqual(float(item["quantity"]), 2.5)
                self.assertEqual(float(item["discount"]), 12.5)
                self.assertAlmostEqual(float(item["unit_price"]), 100.0, places=2)

                document = self._registered_document(order, doc_type)
                self.assertEqual(document.related_ref, order)
                self.assertEqual(document.provider, "invoicexpress")
                self.assertEqual(document.document_kind, "commercial")
                self.assertEqual(document.state, "done")
                self.assertEqual(document.remote_id, str(remote_id))
                self.assertIn(f"TEST/{remote_id}", document.name)
                self.assertEqual(document.referencia_externa, reference)
                self.assertEqual(document.preview_url, PREVIEW_URL)
        # OR and PF of one order share the business reference.
        self.assertEqual(len(references), 1)
        self.assertEqual(len(client_codes), 1)

    def test_client_order_ref_change_blocks_print_until_reissued(self, request):
        """Editing the customer reference invalidates the issued document."""
        order = self._order()
        request.side_effect = partial(self._respond, draft_total=order.amount_total)
        order.action_l10n_pt_issue_document()
        self.assertEqual(len(self._registered_document(order, "OR")), 1)

        order.client_order_ref = "CUST-PO-2"
        with self.assertRaisesRegex(UserError, "Issue the fiscal document"):
            self._print(order)

        order.action_l10n_pt_issue_document()
        documents = self._registered_document(order, "OR").sorted("id")
        self.assertEqual(len(documents), 2)
        self.assertNotEqual(documents[0].payload_hash, documents[1].payload_hash)
        self.assertTrue(documents[0].referencia_externa.endswith("CUST-PO-1"))
        self.assertTrue(documents[1].referencia_externa.endswith("CUST-PO-2"))

    def test_draft_total_mismatch_prevents_finalization(self, request):
        """A draft with the wrong total is reported, not finalized or registered."""
        order = self._order()
        request.side_effect = partial(self._respond, draft_total=211)

        with self.assertRaisesRegex(UserError, r"\b42\b"):
            order.action_l10n_pt_issue_document()

        changes = self._estimate_changes(request)
        self.assertEqual([change[:2] for change in changes], [("POST", "/quotes.json")])
        self.assertFalse(
            self.documents.search([("related_ref", "=", f"sale.order,{order.id}")])
        )

    def test_lost_create_response_reports_where_to_check(self, request):
        """A lost POST response tells the user where to check before issuing again."""
        order = self._order()
        draft_total = order.amount_total
        wire_error = "Connection dropped: api_key=do-not-display"

        def respond(method, url, **kwargs):
            if method == "POST" and urlsplit(url).path == "/quotes.json":
                raise RequestConnectionError(wire_error)
            return self._respond(method, url, draft_total=draft_total, **kwargs)

        request.side_effect = respond
        with self.assertRaises(UserError) as error:
            order.action_l10n_pt_issue_document()

        changes = self._estimate_changes(request)
        self.assertEqual([change[:2] for change in changes], [("POST", "/quotes.json")])
        self._assert_uncertain_issue(error.exception, order, changes[0][2], wire_error)

    def test_lost_finalize_response_reports_known_draft(self, request):
        """A lost finalize response tells the user which draft to check."""
        order = self._order()
        draft_total = order.amount_total
        wire_error = "Finalization response lost: api_key=do-not-display"

        def respond(method, url, **kwargs):
            response = self._respond(method, url, draft_total=draft_total, **kwargs)
            if method == "PUT" and urlsplit(url).path == "/quotes/42/change-state.json":
                self.assertEqual(response.json()["quote"]["status"], "final")
                raise RequestConnectionError(wire_error)
            return response

        request.side_effect = respond
        with self.assertRaises(UserError) as error:
            order.action_l10n_pt_issue_document()

        changes = self._estimate_changes(request)
        self.assertEqual(
            [change[:2] for change in changes],
            [("POST", "/quotes.json"), ("PUT", "/quotes/42/change-state.json")],
        )
        self.assertRegex(str(error.exception), r"\b42\b")
        self._assert_uncertain_issue(error.exception, order, changes[0][2], wire_error)

    def test_same_name_client_with_other_vat_prevents_issue(self, request):
        """A code lookup must not accept a same-name client with a different VAT ID."""
        order = self._order()
        request.side_effect = partial(
            self._respond, draft_total=order.amount_total, existing_vat="PT509442013"
        )

        with self.assertRaises(UserError):
            order.action_l10n_pt_issue_document()

        lookup_url = f"https://{API_HOST}/clients/find-by-code.json"
        self.assertIn(
            ("GET", lookup_url), [call.args for call in request.call_args_list]
        )
        self.assertFalse(self._estimate_changes(request))
        self.assertFalse(self._registered_document(order, "OR"))

    def test_confirmed_order_issues_as_or(self, request):
        """InvoiceXpress has no NE endpoint: a confirmed order issues an OR."""
        order = self._order()
        order.action_confirm()
        request.side_effect = partial(self._respond, draft_total=order.amount_total)

        order.action_l10n_pt_issue_document()

        changes = self._estimate_changes(request)
        self.assertEqual(
            [change[:2] for change in changes],
            [("POST", "/quotes.json"), ("PUT", "/quotes/42/change-state.json")],
        )
        document = self._registered_document(order, "OR")
        self.assertEqual(document.state, "done")
        self.assertFalse(self._registered_document(order, "NE"))

    def test_annul_proforma_sends_reason(self, request):
        """The salesperson annuls the proforma via v2 without cancelling the sale."""
        order = self._order()
        order.action_confirm()
        request.side_effect = partial(self._respond, draft_total=order.amount_total)
        order.action_l10n_pt_issue_proforma()
        document = self._registered_document(order, "PF")
        reason = "Customer requested different terms"
        wizard = self.env["l10n_pt.sale.fiscal.cancel"].create(
            {"fiscal_document_id": document.id, "reason": reason}
        )

        request.reset_mock()
        wizard.action_confirm()

        self.assertEqual(
            self._estimate_changes(request),
            [
                (
                    "PUT",
                    "/proformas/43/change-state.json",
                    {"proforma": {"state": "canceled", "message": reason}},
                )
            ],
        )
        self.assertEqual(document.state, "cancel")
        self.assertEqual(order.state, "sale")

    def test_account_switch_blocks_annulment_and_pdf_retry(self, request):
        """Changing credentials cannot operate on a document in another account."""
        order = self._order()
        request.side_effect = partial(self._respond, draft_total=order.amount_total)
        order.action_l10n_pt_issue_document()
        document = self._registered_document(order, "OR")
        wizard = self.env["l10n_pt.sale.fiscal.cancel"].create(
            {"fiscal_document_id": document.id, "reason": "Customer withdrew the quote"}
        )
        order.company_id.invoicexpress_account_name = "different-sales-test"
        request.reset_mock()

        with self.assertRaises(UserError):
            wizard.action_confirm()
        with self.assertRaises(UserError):
            document.action_l10n_pt_retry_sale_pdf()

        request.assert_not_called()
        self.assertEqual(document.state, "done")
        self.assertFalse(document.pdf_attachment_id)

    def test_issuance_note_carries_the_rendered_pdf(self, request):
        """The PDF renders after a pending 202 and lands on the chatter note."""
        order = self._order()
        request.side_effect = partial(
            self._respond,
            draft_total=order.amount_total,
            pdf_url=PDF_URL,
            pdf_pending=1,
        )
        buffer = BytesIO()
        writer = PdfFileWriter()
        writer.add_blank_page(200, 200)
        writer.write(buffer)
        download = Mock(status_code=200, content=buffer.getvalue())

        with patch("requests.get", return_value=download):
            order.action_l10n_pt_issue_document()

        document = self._registered_document(order, "OR")
        self.assertTrue(document.pdf_attachment_id)
        note = order.message_ids.filtered(lambda m: document.name in (m.body or ""))[:1]
        self.assertTrue(note)
        self.assertIn(document.pdf_attachment_id, note.attachment_ids)

    def test_retry_pending_pdf_links_provider_attachment(self, request):
        """After a pending PDF, retry downloads and links the fiscal PDF."""
        order = self._order()
        request.side_effect = partial(self._respond, draft_total=order.amount_total)
        order.action_l10n_pt_issue_document()
        document = self._registered_document(order, "OR")
        pdf_endpoint = f"https://{API_HOST}/api/pdf/42.json"
        self.assertIn(
            ("GET", pdf_endpoint), [call.args for call in request.call_args_list]
        )
        self.assertFalse(document.pdf_attachment_id)

        buffer = BytesIO()
        writer = PdfFileWriter()
        writer.add_blank_page(200, 200)
        writer.write(buffer)
        pdf = buffer.getvalue()
        request.reset_mock()
        request.side_effect = partial(
            self._respond, draft_total=order.amount_total, pdf_url=PDF_URL
        )
        download = Mock(status_code=200, content=pdf)
        with patch("requests.get", return_value=download) as get:
            document.action_l10n_pt_retry_sale_pdf()

        self.assertEqual(
            [call.args for call in request.call_args_list], [("GET", pdf_endpoint)]
        )
        get.assert_called_once_with(PDF_URL, timeout=15, allow_redirects=False)
        self.assertTrue(document.pdf_attachment_id)
        self.assertEqual(bytes(document.pdf_attachment_id.raw), pdf)

    def test_unsupported_taxes_do_not_contact_provider(self, request):
        """Missing, multiple, fixed, or unexplained zero VAT prevent issuance."""
        fixed = self._tax("Fixed VAT", 2, amount_type="fixed")
        reduced = self._tax("Reduced VAT", 6)
        # Legacy chart data can contain zero VAT before a reason is selected.
        zero = self._tax("Zero VAT without exemption", 0, chart_template_load=True)
        for label, taxes in (
            ("missing", self.env["account.tax"]),
            ("multiple", self.vat | reduced),
            ("fixed", fixed),
            ("zero without exemption", zero),
        ):
            with self.subTest(tax=label):
                order = self._order()
                order.order_line.filtered("product_id").tax_ids = taxes
                with self.assertRaises(UserError):
                    order.action_l10n_pt_issue_document()
                request.assert_not_called()
                self.assertFalse(self._registered_document(order, "OR"))

    def _assert_uncertain_issue(self, error, order, post_body, wire_error):
        message = str(error)
        reference = post_body["quote"]["reference"]
        self.assertTrue(reference)
        self.assertIn(reference, message)
        self.assertIn(order.company_id.invoicexpress_account_name, message)
        self.assertRegex(message, r"(?i)\b(?:check|verify|reconcile|review)\b")
        self.assertNotIn(wire_error, message)
        self.assertNotIn("do-not-display", message)
        self.assertFalse(
            self.documents.search([("related_ref", "=", f"sale.order,{order.id}")])
        )

    @classmethod
    def _tax(cls, name, amount, *, chart_template_load=False, **values):
        taxes = cls.env["account.tax"]
        if chart_template_load:
            taxes = taxes.with_context(chart_template_load=True)
        return taxes.create(
            {
                "name": name,
                "amount": amount,
                "company_id": cls.env.company.id,
                "tax_group_id": cls.tax_group.id,
                "type_tax_use": "sale",
                **values,
            }
        )

    def _order(self):
        return self.env["sale.order"].create(
            {
                "partner_id": self.partner.id,
                "partner_invoice_id": self.invoice_address.id,
                "pricelist_id": self.pricelist.id,
                "document_tax_mode": "tax_included",
                "client_order_ref": "CUST-PO-1",
                "order_line": [
                    Command.create({"display_type": "line_section", "name": "Scope"}),
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 2.5,
                            "price_unit": 123,
                            "discount": 12.5,
                            "tax_ids": [Command.set(self.vat.ids)],
                        }
                    ),
                    Command.create({"display_type": "line_note", "name": "Note"}),
                ],
            }
        )

    def _print(self, order, report_xmlid="sale.action_report_saleorder"):
        """Render the sale report the way the Print menu does."""
        report = self.env.ref(report_xmlid)
        report._render_qweb_pdf(report.report_name, order.ids)

    def _registered_document(self, order, doc_type):
        return self.documents.search(
            [
                ("related_ref", "=", f"sale.order,{order.id}"),
                ("doc_type", "=", doc_type),
            ]
        )

    def _estimate_changes(self, request):
        changes = []
        for call in request.call_args_list:
            method, url = call.args
            path = urlsplit(url).path
            if method in ("POST", "PUT") and path.startswith(("/quotes", "/proformas")):
                body = self._body(call.kwargs)
                changes.append((method, path, body))
        return changes

    def _respond(
        self,
        method,
        url,
        *,
        draft_total,
        existing_vat=None,
        pdf_url=None,
        pdf_pending=0,
        **kwargs,
    ):
        parsed = urlsplit(url)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, API_HOST)
        self.assertEqual(kwargs["params"]["api_key"], "fixture-key")
        path = parsed.path
        for endpoint, kind in (
            ("quotes", "Quote"),
            ("proformas", "Proforma"),
        ):
            root = endpoint[:-1]
            if path == f"/{endpoint}.json" and method == "POST":
                # Each new estimate gets a fresh remote id, starting at the
                # fixture ids 42/43 asserted throughout the tests.
                sequence = getattr(self, "_remote_sequence", None) or {
                    "quotes": 42,
                    "proformas": 43,
                }
                self._remote_sequence = sequence
                remote_id = sequence[endpoint]
                sequence[endpoint] = remote_id + 2
                estimate = {"id": remote_id, "type": kind, "permalink": PREVIEW_URL}
                estimate.update(status="draft", total=draft_total)
                return self._response({root: estimate}, 201)
            change = re.fullmatch(rf"/{endpoint}/(\d+)/change-state\.json", path)
            if change and method == "PUT":
                remote_id = int(change.group(1))
                estimate = {"id": remote_id, "type": kind, "permalink": PREVIEW_URL}
                status = self._body(kwargs)[root]["state"]
                estimate.update(
                    status="final" if status == "finalized" else status,
                    inverted_sequence_number=f"TEST/{remote_id}",
                    atcud=f"TESTATCUD-{remote_id}",
                )
                return self._response({root: estimate})
        if method == "GET" and path.startswith("/api/pdf/"):
            if pdf_url:
                pending_left = getattr(self, "_pdf_pending_left", pdf_pending)
                self._pdf_pending_left = max(0, pending_left - 1)
                if pending_left:
                    return self._response({}, 202)
                return self._response({"output": {"pdfUrl": pdf_url}})
            return self._response({}, 202)
        if path == "/taxes.json":
            tax = {"id": 23, "name": self.vat.name, "value": 23, "region": "PT"}
            payload = {"tax": tax} if method == "POST" else {"taxes": [tax]}
            return self._response(payload)
        if method == "GET" and path == "/clients/find-by-code.json":
            if existing_vat:
                return self._response(
                    {
                        "client": {
                            "id": CLIENT_ID,
                            "code": kwargs["params"]["client_code"],
                            "name": self.invoice_address.name,
                            "fiscal_id": existing_vat,
                        }
                    }
                )
            return self._response({}, 404)
        if method == "POST" and path == "/clients.json":
            client = dict(
                self._body(kwargs)["client"], id=CLIENT_ID, fiscal_id=CLIENT_VAT
            )
            return self._response({"client": client}, 201)
        self.fail(f"Unexpected InvoiceXpress request: {method} {path}")

    @staticmethod
    def _body(kwargs):
        return kwargs["json"] if "json" in kwargs else json.loads(kwargs["data"])

    @staticmethod
    def _response(payload, status=200):
        response = Mock(status_code=status, text=json.dumps(payload))
        response.json.return_value = payload
        return response
