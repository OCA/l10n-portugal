# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import itertools
import json
from unittest.mock import Mock, patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import common, tagged

PDF_BYTES = b"%PDF-1.4 faturacerto guia fixture"


def _fc_response(payload=None, status_code=200, content=None):
    response = Mock()
    response.status_code = status_code
    if content is not None:
        response.content = content
    else:
        response.content = json.dumps(payload).encode() if payload is not None else b""
    response.json.return_value = payload
    return response


def _series_entry(doc_type, serie_id, **overrides):
    entry = {
        "id": serie_id,
        "codigo": f"{doc_type}{fields.Date.today().year}A",
        "tipo_documento": doc_type,
        "ano": fields.Date.today().year,
        "ativa": True,
        "comunicada": True,
        "tipo_serie": "N",
        "encerrada": False,
    }
    return entry | overrides


class _GuiaTransport:
    """Fake ``requests.request`` routing the FaturaCerto guias endpoints.

    Every call is recorded in ``calls``; issued guias get sequential
    remote ids and are tracked so ``GET /guias/{id}`` reports them
    ``anulado`` after ``/anular``.
    """

    _seq = itertools.count(501)

    def __init__(self, series=None):
        self.series = series if series is not None else [_series_entry("GT", 9)]
        self.calls = []
        self.anulled = set()

    def __call__(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        path = url.split("/api/v1/", 1)[-1]
        params = kwargs.get("params") or {}
        if method == "GET" and path == "series":
            doc_type = params.get("tipo_documento")
            data = (
                self.series
                if doc_type is None
                else [s for s in self.series if s.get("tipo_documento") == doc_type]
            )
            return _fc_response({"data": data})
        if method == "POST" and path == "clientes":
            return _fc_response({"data": {"id": 77}}, status_code=201)
        if method == "PATCH" and path.startswith("clientes/"):
            return _fc_response({"data": {"id": int(path.rsplit("/", 1)[-1])}})
        if method == "POST" and path == "artigos/obter-ou-criar":
            return _fc_response({"data": {"id": 900}}, status_code=201)
        if method == "POST" and path == "guias":
            return _fc_response(self._echo_guia(kwargs.get("json")), status_code=201)
        if path.startswith("guias/"):
            remote_id = int(path.split("/")[1])
            if path.endswith("/anular") and method == "POST":
                self.anulled.add(remote_id)
                return _fc_response({"data": {"estado": "anulado"}})
            if path.endswith("/pdf") and method == "GET":
                return _fc_response(status_code=200, content=PDF_BYTES)
            if method == "GET":
                return _fc_response(
                    {
                        "data": {
                            "id": remote_id,
                            "estado": (
                                "anulado" if remote_id in self.anulled else "emitido"
                            ),
                        }
                    }
                )
        raise AssertionError(f"Unexpected FaturaCerto call: {method} {url}")

    def _echo_guia(self, payload):
        serie = next((s for s in self.series if s["id"] == payload["serie_id"]), {})
        doc_type = serie.get("tipo_documento", "GT")
        remote_id = next(self._seq)
        return {
            "data": {
                "id": remote_id,
                "tipo_documento": doc_type,
                "numero_completo": (
                    f"{doc_type} {serie.get('codigo', 'A')}/{remote_id - 500}"
                ),
                "atcud": "TESTATCUD-GT1",
                "estado": "emitido",
                "data_emissao": payload["data_emissao"],
                "total_liquido_centimos": 0,
                "total_iva_centimos": 0,
                "total_centimos": 0,
                "linhas": [
                    {
                        "id": 950 + i,
                        **{k: v for k, v in line.items() if k != "artigo_id"},
                    }
                    for i, line in enumerate(payload["linhas"], start=1)
                ],
                "links": {"pdf": "https://example.test/guia.pdf"},
            }
        }

    def posts(self, path="guias"):
        return [
            call
            for call in self.calls
            if call["method"] == "POST" and call["url"].endswith(f"/api/v1/{path}")
        ]


@tagged("post_install", "-at_install")
class TestStockFaturacerto(common.TransactionCase):
    """FaturaCerto issues GT guias on validated deliveries and supports
    issuing several transport documents per picking."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.account_fiscal_country_id = cls.env.ref("base.pt")
        cls.company.currency_id = cls.env.ref("base.EUR")
        cls.company.l10n_pt_faturacerto_api_key = "TEST-API-KEY"
        cls.company.l10n_pt_faturacerto_environment = "sandbox"
        cls.provider = cls.env["l10n_pt.fiscal.provider"]._register_provider(
            "faturacerto"
        )
        cls.tax_23 = cls.env["account.tax"].search(
            [
                ("type_tax_use", "=", "sale"),
                ("amount", "=", 23.0),
                ("company_id", "=", cls.company.id),
            ],
            limit=1,
        )
        if not cls.tax_23:
            tax_group = cls.env["account.tax.group"].create(
                {
                    "name": "IVA",
                    "country_id": cls.env.ref("base.pt").id,
                }
            )
            cls.tax_23 = cls.env["account.tax"].create(
                {
                    "name": "IVA 23%",
                    "amount": 23.0,
                    "amount_type": "percent",
                    "type_tax_use": "sale",
                    "company_id": cls.company.id,
                    "tax_group_id": tax_group.id,
                }
            )
        cls.picking_type = cls.env["stock.picking.type"].search(
            [
                ("code", "=", "outgoing"),
                ("company_id", "=", cls.company.id),
            ],
            limit=1,
        )
        if not cls.picking_type:
            raise common.SkipTest("No outgoing operation type available")
        # The provider supports per-document series, so issuance
        # requires a pick: pin a local mirror of the mocked remote
        # GT series (id 9) on the operation type.
        cls.fiscal_series = cls.env["l10n_pt.fiscal.series"].create(
            {
                "provider_id": cls.provider.id,
                "company_id": cls.company.id,
                "remote_code": "9",
                "code": "GT2026A",
                "doc_type": "GT",
                "name": "GT series",
            }
        )
        cls.picking_type.write(
            {
                "l10n_pt_doc_provider_id": cls.provider.id,
                "l10n_pt_doc_type": "GT",
                "l10n_pt_doc_series_id": cls.fiscal_series.id,
            }
        )

    def tearDown(self):
        self.picking_type.write(
            {
                "l10n_pt_doc_series_id": False,
                "l10n_pt_doc_type": False,
                "l10n_pt_doc_provider_id": False,
            }
        )
        super().tearDown()

    def _picking(self, product=None):
        if not product:
            template = self.env["product.template"].create(
                {
                    "name": "Guia Test Product",
                    "is_storable": True,
                    "taxes_id": [(6, 0, [self.tax_23.id])],
                }
            )
            product = template.product_variant_id
        partner = self.env["res.partner"].create(
            {
                "name": "Guia Test Partner",
                "country_id": self.env.ref("base.pt").id,
                "street": "Rua do Teste, 1",
                "city": "Lisboa",
                "zip": "1000-001",
            }
        )
        src_location = self.picking_type.default_location_src_id.id
        dest_location = self.picking_type.default_location_dest_id.id
        return self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type.id,
                "partner_id": partner.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": product.id,
                            "product_uom_qty": 2,
                            "location_id": src_location,
                            "location_dest_id": dest_location,
                        },
                    )
                ],
            }
        )

    def _validate(self, picking, transport):
        with patch("requests.request", side_effect=transport):
            picking.action_confirm()
            for move in picking.move_ids:
                self.env["stock.move.line"].create(
                    {
                        "move_id": move.id,
                        "picking_id": picking.id,
                        "product_id": move.product_id.id,
                        "uom_id": move.uom_id.id,
                        "quantity": move.product_uom_qty,
                        "location_id": move.location_id.id,
                        "location_dest_id": move.location_dest_id.id,
                    }
                )
            picking.button_validate()
        picking.invalidate_recordset()

    def test_validate_issues_transport_document(self):
        """Validating a delivery issues a GT guia and registers it."""
        transport = _GuiaTransport()
        picking = self._picking()
        self._validate(picking, transport)
        self.assertEqual(picking.state, "done")
        self.assertTrue(picking.l10n_pt_doc_id)
        self.assertTrue(picking.l10n_pt_doc_number)
        posts = transport.posts("guias")
        self.assertEqual(len(posts), 1)
        payload = posts[0]["json"]
        self.assertEqual(payload["serie_id"], 9)
        self.assertIn("movimento_inicio", payload)
        self.assertEqual(
            payload["data_emissao"],
            fields.Date.to_string(picking.date_done.date()),
        )
        self.assertEqual(len(payload["linhas"]), 1)
        line = payload["linhas"][0]
        self.assertEqual(line["artigo_id"], 900)
        self.assertEqual(line["quantidade"], "2.000")
        self.assertEqual(line["preco_unitario_centimos"], 0)
        self.assertEqual(line["taxa_iva"], "23.00")
        self.assertTrue(payload["referencia_externa"].startswith("ODOO-"))
        documents = self.env["l10n_pt.fiscal.document"].search(
            [("related_ref", "=", f"stock.picking,{picking.id}")]
        )
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents.document_kind, "transport")
        self.assertEqual(documents.doc_type, "GT")
        self.assertEqual(documents.state, "done")
        self.assertTrue(documents.pdf_attachment_id)

    def test_issue_again_creates_second_guia(self):
        """The manual action issues an additional guia; the picking
        pointer moves to the newest document and both stay registered."""
        transport = _GuiaTransport()
        picking = self._picking()
        self._validate(picking, transport)
        first_remote_id = picking.l10n_pt_doc_id
        with patch("requests.request", side_effect=transport):
            picking.action_l10n_pt_issue_document()
        picking.invalidate_recordset()
        posts = transport.posts("guias")
        self.assertEqual(len(posts), 2)
        refs = [post["json"]["referencia_externa"] for post in posts]
        self.assertNotEqual(refs[0], refs[1])
        self.assertNotEqual(picking.l10n_pt_doc_id, first_remote_id)
        documents = self.env["l10n_pt.fiscal.document"].search(
            [("related_ref", "=", f"stock.picking,{picking.id}")]
        )
        self.assertEqual(len(documents), 2)
        self.assertEqual(documents.mapped("state"), ["done", "done"])

    def test_cancel_annuls_every_guia(self):
        """Cancelling the fiscal documents annuls all issued guias
        remotely and mirrors every registry row to cancel; the
        validated picking itself stays done."""
        transport = _GuiaTransport()
        picking = self._picking()
        self._validate(picking, transport)
        with patch("requests.request", side_effect=transport):
            picking.action_l10n_pt_issue_document()
        with patch("requests.request", side_effect=transport):
            picking.action_l10n_pt_cancel_documents()
        picking.invalidate_recordset()
        self.assertEqual(picking.state, "done")
        anular_posts = [
            call
            for call in transport.calls
            if call["method"] == "POST" and call["url"].endswith("/anular")
        ]
        self.assertEqual(len(anular_posts), 2)
        documents = self.env["l10n_pt.fiscal.document"].search(
            [("related_ref", "=", f"stock.picking,{picking.id}")]
        )
        self.assertEqual(documents.mapped("state"), ["cancel", "cancel"])

    def test_action_cancel_refuses_done_picking(self):
        """A validated picking cannot be cancelled; nothing is annulled
        remotely before the refusal."""
        transport = _GuiaTransport()
        picking = self._picking()
        self._validate(picking, transport)
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
        ):
            picking.action_cancel()
        self.assertFalse(
            [
                call
                for call in transport.calls
                if call["method"] == "POST" and call["url"].endswith("/anular")
            ]
        )

    def test_non_transport_doc_type_is_rejected(self):
        """An operation type configured with an invoice document type
        cannot issue on a delivery."""
        self.picking_type.write({"l10n_pt_doc_type": "FT"})
        transport = _GuiaTransport()
        picking = self._picking()
        with self.assertRaises(UserError):
            self._validate(picking, transport)
        self.assertFalse(transport.posts("guias"))

    def test_issue_action_requires_done_picking(self):
        """The manual issuance action refuses unvalidated pickings."""
        transport = _GuiaTransport()
        picking = self._picking()
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
        ):
            picking.action_l10n_pt_issue_document()
        self.assertFalse(transport.posts("guias"))
