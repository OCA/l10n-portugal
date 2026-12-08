# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import itertools
import json
from decimal import ROUND_HALF_UP, Decimal
from unittest.mock import Mock, patch

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import common

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

PDF_BYTES = b"%PDF-1.4 faturacerto fixture"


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
        "codigo": f"{doc_type}2026A",
        "tipo_documento": doc_type,
        "ano": 2026,
        "ativa": True,
        "comunicada": True,
        "tipo_serie": "N",
        "encerrada": False,
    }
    return entry | overrides


class _FaturaCertoTransport:
    """Fake ``requests.request`` routing FaturaCerto endpoints.

    ``post_document`` may be a dict, a callable receiving the JSON
    payload, or None for the default echo that computes totals from the
    lines. ``get_document`` is a callable receiving the remote id.
    Every call is recorded in ``calls``.
    """

    # Issued numbers must be unique per journal, like the provider's;
    # tests reset it so the first document of each test is ``/1``.
    _doc_seq = itertools.count(1)

    def __init__(
        self,
        *,
        series=None,
        post_document=None,
        post_status=201,
        get_document=None,
        retificaveis=None,
        pdf=PDF_BYTES,
        pdf_status=200,
        post_client=None,
        patch_client=None,
        patch_status=200,
        post_artigo=None,
        post_anular=None,
        anular_status=200,
        next_artigo_id=900,
        post_recibo=None,
        post_recibo_status=201,
        get_recibo=None,
    ):
        self.series = (
            series
            if series is not None
            else [
                _series_entry("FT", 1),
                _series_entry("NC", 2),
            ]
        )
        self.post_document = post_document
        self.post_status = post_status
        self.get_document = get_document
        self.retificaveis = retificaveis
        self.pdf = pdf
        self.pdf_status = pdf_status
        self.post_client = post_client
        self.patch_client = patch_client
        self.patch_status = patch_status
        self.post_artigo = post_artigo
        self.post_anular = post_anular
        self.anular_status = anular_status
        self.next_artigo_id = next_artigo_id
        self.post_recibo = post_recibo
        self.post_recibo_status = post_recibo_status
        self.get_recibo = get_recibo
        self.calls = []

    def __call__(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        path = url.split("/api/v1/", 1)[-1]
        params = kwargs.get("params") or {}
        payload = kwargs.get("json")
        if method == "GET" and path == "series":
            doc_type = params.get("tipo_documento")
            data = (
                self.series
                if doc_type is None
                else [s for s in self.series if s.get("tipo_documento") == doc_type]
            )
            return _fc_response({"data": data})
        if method == "POST" and path == "clientes":
            data = (
                self.post_client(payload)
                if callable(self.post_client)
                else (self.post_client or {"data": {"id": 77}})
            )
            return _fc_response(data, status_code=201)
        if method == "PATCH" and path.startswith("parceiro/empresas/"):
            return _fc_response({"data": {"id": int(path.rsplit("/", 1)[-1])}})
        if method == "PATCH" and path.startswith("clientes/"):
            data = (
                self.patch_client(payload)
                if callable(self.patch_client)
                else (
                    self.patch_client or {"data": {"id": int(path.rsplit("/", 1)[-1])}}
                )
            )
            return _fc_response(data, status_code=self.patch_status)
        if method == "POST" and path == "artigos/obter-ou-criar":
            artigo_id = self.next_artigo_id
            self.next_artigo_id += 1
            data = (
                self.post_artigo(payload)
                if callable(self.post_artigo)
                else (self.post_artigo or {"data": {"id": artigo_id}})
            )
            return _fc_response(data, status_code=201)
        if method == "POST" and path == "recibos":
            data = (
                self.post_recibo(payload)
                if callable(self.post_recibo)
                else (self.post_recibo or self._echo_recibo(payload))
            )
            return _fc_response(data, status_code=self.post_recibo_status)
        if method == "POST" and path == "documentos":
            data = (
                self.post_document(payload)
                if callable(self.post_document)
                else self.post_document
            )
            if data is None:
                data = self._echo_document(payload)
            return _fc_response(data, status_code=self.post_status)
        if method == "GET" and path.endswith("/linhas-retificaveis"):
            data = self.retificaveis
            if callable(data):
                data = data(path)
            return _fc_response({"data": data if data is not None else {"linhas": []}})
        if method == "GET" and path.endswith("/pdf"):
            return _fc_response(status_code=self.pdf_status, content=self.pdf)
        if method == "POST" and path.endswith("/anular"):
            data = (
                self.post_anular(payload)
                if callable(self.post_anular)
                else (self.post_anular or {"data": {"estado": "anulado"}})
            )
            return _fc_response(data, status_code=self.anular_status)
        if method == "GET" and path.startswith("recibos/"):
            remote_id = path[len("recibos/") :]
            data = (
                self.get_recibo(remote_id)
                if callable(self.get_recibo)
                else (
                    self.get_recibo
                    or {"data": {"id": int(remote_id), "estado": "emitido"}}
                )
            )
            return _fc_response(data)
        if method == "GET" and path.startswith("documentos/"):
            remote_id = path[len("documentos/") :]
            data = (
                self.get_document(remote_id)
                if callable(self.get_document)
                else self.get_document
            )
            return _fc_response(data)
        raise AssertionError(f"Unexpected FaturaCerto call: {method} {url}")

    def _echo_document(self, payload, doc_id=501, serie_prefix=None):
        """Build a Documento response mirroring the request totals."""
        net = 0
        iva = 0
        remote_lines = []
        for index, line in enumerate(payload["linhas"], start=1):
            qty = Decimal(str(line["quantidade"]))
            price = Decimal(line["preco_unitario_centimos"])
            discount = Decimal(str(line.get("desconto_percentagem") or 0))
            line_net = int(
                (qty * price * (100 - discount) / 100).quantize(
                    Decimal(1), rounding=ROUND_HALF_UP
                )
            )
            net += line_net
            rate = Decimal(str(line["taxa_iva"]))
            iva += int(
                (Decimal(line_net) * rate / 100).quantize(
                    Decimal(1), rounding=ROUND_HALF_UP
                )
            )
            remote_lines.append(
                {
                    "id": 900 + index,
                    "artigo_id": line.get("artigo_id"),
                    "descricao": line.get("descricao"),
                    "quantidade": line["quantidade"],
                    "taxa_iva": line["taxa_iva"],
                }
            )
        serie = next((s for s in self.series if s["id"] == payload["serie_id"]), {})
        doc_type = serie.get("tipo_documento", "FT")
        prefix = serie_prefix or serie.get("codigo", "A")
        # Remote totals are always in EUR: foreign-currency documents
        # convert through the echoed taxa_cambio.
        rate = Decimal(str(payload.get("taxa_cambio") or 1))
        return {
            "data": {
                "id": doc_id,
                "tipo_documento": doc_type,
                "numero_completo": f"{doc_type} {prefix}/{next(self._doc_seq)}",
                "atcud": "TESTATCUD-1",
                "estado": "emitido",
                "estado_pagamento": (
                    "em_aberto" if doc_type == "FT" else "nao_aplicavel"
                ),
                "data_emissao": payload["data_emissao"],
                "total_liquido_centimos": int(
                    (Decimal(net) * rate).quantize(Decimal(1), rounding=ROUND_HALF_UP)
                ),
                "total_iva_centimos": int(
                    (Decimal(iva) * rate).quantize(Decimal(1), rounding=ROUND_HALF_UP)
                ),
                "total_centimos": int(
                    (Decimal(net + iva) * rate).quantize(
                        Decimal(1), rounding=ROUND_HALF_UP
                    )
                ),
                "moeda": payload.get("moeda", "EUR"),
                "taxa_cambio": payload.get("taxa_cambio"),
                "linhas": remote_lines,
            }
        }

    _recibo_seq = itertools.count(601)

    def _echo_recibo(self, payload):
        """Build a Recibo response mirroring the request."""
        if "documentos" in payload:
            valor = sum(entry["valor_centimos"] for entry in payload["documentos"])
        else:
            valor = payload.get("valor_centimos") or 0
        remote_id = next(self._recibo_seq)
        return {
            "data": {
                "id": remote_id,
                "numero_completo": f"RG RG2026A/{remote_id - 600}",
                "atcud": "TESTATCUD-RG1",
                "estado": "emitido",
                "documento_id": payload.get("documento_id"),
                "data_pagamento": payload.get("data_pagamento"),
                "valor_centimos": valor,
                "metodo": payload.get("metodo"),
                "referencia_externa": payload.get("referencia_externa"),
                "links": {"pdf": "https://example.test/receipt.pdf"},
            }
        }

    def posts(self, path="documentos"):
        return [
            call
            for call in self.calls
            if call["method"] == "POST" and call["url"].endswith(f"/api/v1/{path}")
        ]

    def gets(self, fragment):
        return [
            call
            for call in self.calls
            if call["method"] == "GET" and fragment in call["url"]
        ]


@common.tagged("post_install", "-at_install")
class TestFaturaCertoProvider(AccountTestInvoicingCommon):
    """The FaturaCerto adapter issues FT/NC documents through the API."""

    country_code = "PT"
    chart_template = "pt"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.change_company_country(cls.company, cls.env.ref("base.pt"))
        cls.company.l10n_pt_faturacerto_api_key = "TEST-API-KEY"
        cls.faturacerto_record = cls.env["l10n_pt.fiscal.provider"]._register_provider(
            "faturacerto"
        )
        cls.sale_journal = cls.company_data["default_journal_sale"]
        cls.sale_journal.write({"l10n_pt_doc_provider_id": cls.faturacerto_record.id})
        cls.tax_23 = cls.company_data["default_tax_sale"]
        cls.consumer = cls.env["res.partner"].create({"name": "Final Consumer"})

    def setUp(self):
        super().setUp()
        _FaturaCertoTransport._doc_seq = itertools.count(1)
        _FaturaCertoTransport._recibo_seq = itertools.count(601)

    def _make_invoice(
        self,
        move_type="out_invoice",
        partner=None,
        lines=None,
        journal=None,
        currency=None,
        **line_vals,
    ):
        if lines is None:
            line_vals = {
                "product_id": self.product_a.id,
                "name": "Widget",
                "quantity": 2,
                "price_unit": 100.0,
                "discount": 10.0,
                "tax_ids": [Command.set([self.tax_23.id])],
            } | line_vals
            lines = [Command.create(line_vals)]
        vals = {
            "move_type": move_type,
            "partner_id": (partner or self.consumer).id,
            "journal_id": (journal or self.sale_journal).id,
            "invoice_date": "2026-01-15",
            "invoice_line_ids": lines,
        }
        if currency:
            vals["currency_id"] = currency.id
        return self.env["account.move"].create(vals)

    def _ensure_doc_series(self, move):
        """Pick a local series on the move, like a user would.

        Confirming on a provider-managed journal requires the Document
        Series field; tests that do not exercise series resolution get
        the default FT/NC mirror matching the stub's remote ids.
        """
        if move.l10n_pt_doc_series_id:
            return move.l10n_pt_doc_series_id
        if "debit_origin_id" in move._fields and move.debit_origin_id:
            doc_type = "ND"
        else:
            doc_type = {"out_invoice": "FT", "out_refund": "NC"}.get(move.move_type)
        remote_code = {"FT": "1", "NC": "2", "ND": "3"}.get(doc_type)
        if not remote_code:
            return self.env["l10n_pt.fiscal.series"]
        series = self.env["l10n_pt.fiscal.series"].search(
            [
                ("provider_id", "=", self.faturacerto_record.id),
                ("company_id", "=", self.company.id),
                ("remote_code", "=", remote_code),
            ],
            limit=1,
        )
        if not series:
            series = self.env["l10n_pt.fiscal.series"].create(
                {
                    "provider_id": self.faturacerto_record.id,
                    "company_id": self.company.id,
                    "remote_code": remote_code,
                    "code": f"{doc_type}2026T",
                    "doc_type": doc_type,
                    "name": f"{doc_type}2026T (2026)",
                }
            )
        move.l10n_pt_doc_series_id = series
        return series

    def _post_invoice(self, invoice, transport=None):
        self._ensure_doc_series(invoice)
        transport = transport or _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        invoice.invalidate_recordset()
        return transport

    def _sync_series(self, series=None):
        """Sync the FaturaCerto series mirror and return the records."""
        transport = _FaturaCertoTransport(series=series)
        provider = self.faturacerto_record
        with patch("requests.request", side_effect=transport):
            provider._sync_document_series()
        return (
            self.env["l10n_pt.fiscal.series"]
            .with_context(active_test=False)
            .search([("provider_code", "=", "faturacerto")])
        )

    def test_post_issues_ft_and_caches_pdf(self):
        """Posting resolves the series, upserts article/client data, issues
        the FT and caches its PDF."""
        # NIF-less partners get a dedicated client; reset the stored id
        # so this test always exercises the create (POST) path.
        self.consumer.with_company(self.company).l10n_pt_faturacerto_cliente_id = False
        invoice = self._make_invoice()
        transport = self._post_invoice(invoice)
        self.assertEqual(invoice.state, "posted")
        self.assertEqual(invoice.l10n_pt_doc_id, "501")
        self.assertEqual(invoice.l10n_pt_doc_number, "FT FT2026A/1")
        self.assertEqual(invoice.name, "FT FT2026A/1")
        fiscal_document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search([("related_ref", "=", f"{invoice._name},{invoice.id}")])
        )
        self.assertEqual(fiscal_document.environment, "sandbox")
        # Series lookup, client upsert, article get-or-create, then the
        # issuing POST, then the official PDF.
        paths = [call["url"].split("/api/v1/", 1)[-1] for call in transport.calls]
        self.assertEqual(
            paths,
            [
                "series",
                "clientes",
                "artigos/obter-ou-criar",
                "documentos",
                "documentos/501/pdf",
            ],
        )
        series_call = transport.calls[0]
        self.assertEqual(series_call["params"]["tipo_documento"], "FT")
        self.assertEqual(series_call["headers"]["Authorization"], "Bearer TEST-API-KEY")
        self.assertFalse(series_call["allow_redirects"])
        self.assertEqual(series_call["timeout"], (5, 30))
        article_call = transport.calls[2]
        self.assertEqual(
            article_call["json"]["referencia"],
            self.product_a.default_code or f"ODOO-P{self.product_a.id}",
        )
        self.assertEqual(article_call["json"]["tipo"], "mercadoria")
        post_call = transport.posts("documentos")[-1]
        payload = post_call["json"]
        self.assertEqual(payload["serie_id"], 1)
        self.assertEqual(payload["data_emissao"], "2026-01-15")
        self.assertEqual(payload["cliente_id"], 77)
        self.assertTrue(payload["referencia_externa"].startswith("ODOO-"))
        self.assertLessEqual(len(payload["referencia_externa"]), 100)
        line = payload["linhas"][0]
        self.assertEqual(line["artigo_id"], 900)
        self.assertEqual(line["quantidade"], "2.000")
        self.assertEqual(line["preco_unitario_centimos"], 10000)
        self.assertEqual(line["desconto_percentagem"], 10.0)
        self.assertEqual(line["taxa_iva"], "23.00")
        # Remote line ids are stored for later credit-note matching.
        self.assertEqual(invoice.invoice_line_ids.l10n_pt_doc_line_id, 901)
        # The framework cached the provider PDF as the invoice document.
        self.assertTrue(invoice.invoice_pdf_report_id)
        self.assertEqual(bytes(invoice.invoice_pdf_report_id.raw), PDF_BYTES)

    def test_foreign_currency_invoice_sends_moeda_and_rate(self):
        """A non-EUR invoice issues with ``moeda``/``taxa_cambio`` and
        the article catalog price stays in EUR."""
        usd = self.env.ref("base.USD")
        self.env["res.currency.rate"].create(
            {
                "currency_id": usd.id,
                "name": "2026-01-15",
                "rate": 0.92,
                "company_id": self.company.id,
            }
        )
        artigo_payloads = []

        def capture_artigo(payload):
            artigo_payloads.append(payload)
            return {"data": {"id": 900}}

        invoice = self._make_invoice(currency=usd)
        transport = _FaturaCertoTransport(post_artigo=capture_artigo)
        self._post_invoice(invoice, transport)
        self.assertEqual(invoice.state, "posted")
        self.assertEqual(invoice.l10n_pt_doc_id, "501")
        document_call = transport.posts("documentos")[-1]
        payload = document_call["json"]
        expected_rate = round(
            usd._convert(
                1.0,
                self.env.ref("base.EUR"),
                self.company,
                fields.Date.to_date("2026-01-15"),
                round=False,
            ),
            6,
        )
        self.assertEqual(payload["moeda"], "USD")
        self.assertEqual(payload["taxa_cambio"], expected_rate)
        # Line prices stay in the document currency...
        self.assertEqual(payload["linhas"][0]["preco_unitario_centimos"], 10000)
        # ...while the article catalog price is stored in EUR.
        expected_eur_cents = int(
            (
                Decimal(
                    str(
                        usd._convert(
                            100.0,
                            self.env.ref("base.EUR"),
                            self.company,
                            fields.Date.to_date("2026-01-15"),
                            round=False,
                        )
                    )
                )
                * 100
            ).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        )
        self.assertEqual(
            artigo_payloads[0]["preco_unitario_centimos"], expected_eur_cents
        )

    def test_negative_quantity_line_is_rejected_before_posting(self):
        """A down-payment deduction (negative quantity) cannot be
        issued: FaturaCerto lines require ``quantidade > 0`` and
        ``preco_unitario_centimos >= 0``, so negative lines do not
        exist. The invoice stays a draft."""
        invoice = self._make_invoice(
            lines=[
                Command.create(
                    {
                        "product_id": self.product_a.id,
                        "name": "Widget",
                        "quantity": 2,
                        "price_unit": 100.0,
                        "tax_ids": [Command.set([self.tax_23.id])],
                    }
                ),
                Command.create(
                    {
                        "name": "Down Payment (ref: FT FT2026A/9)",
                        "quantity": -1,
                        "price_unit": 50.0,
                        "tax_ids": [Command.set([self.tax_23.id])],
                    }
                ),
            ]
        )
        self._ensure_doc_series(invoice)
        with (
            patch("requests.request") as request_mock,
            self.assertRaises(UserError),
        ):
            invoice.action_post()
        request_mock.assert_not_called()
        self.assertEqual(invoice.state, "draft")

    def test_zero_quantity_line_is_rejected_before_posting(self):
        """A product line without quantity cannot be issued: the API
        requires ``quantidade > 0`` and the invoice stays a draft."""
        invoice = self._make_invoice(
            lines=[
                Command.create(
                    {
                        "product_id": self.product_a.id,
                        "name": "Widget",
                        "quantity": 0,
                        "price_unit": 100.0,
                        "tax_ids": [Command.set([self.tax_23.id])],
                    }
                )
            ]
        )
        self._ensure_doc_series(invoice)
        with (
            patch("requests.request") as request_mock,
            self.assertRaises(UserError),
        ):
            invoice.action_post()
        request_mock.assert_not_called()
        self.assertEqual(invoice.state, "draft")

    def test_idempotent_replay_is_accepted(self):
        """A 200 replay of the same referencia_externa still links the doc."""
        invoice = self._make_invoice()
        self._ensure_doc_series(invoice)
        transport = _FaturaCertoTransport(post_status=200)
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")
        self.assertEqual(invoice.l10n_pt_doc_id, "501")

    def test_unconfigured_journal_posts_without_issuing(self):
        """Without an API key the invoice posts but never reaches
        FaturaCerto."""
        self.company.l10n_pt_faturacerto_api_key = False
        invoice = self._make_invoice()
        transport = _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        self.assertFalse(transport.calls)
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")
        self.assertFalse(invoice.l10n_pt_doc_id)

    def test_customer_receipts_pass_through(self):
        """out_receipt is not a fiscal invoice and bypasses FaturaCerto."""
        receipt = self._make_invoice(move_type="out_receipt")
        transport = _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            receipt.action_post()
        receipt.invalidate_recordset()
        self.assertEqual(receipt.state, "posted")
        self.assertFalse(receipt.l10n_pt_doc_id)
        self.assertFalse(transport.calls)

    def _reverse_invoice(self, invoice, reason=None):
        wizard = self.env["account.move.reversal"].create(
            {
                "move_ids": [Command.set(invoice.ids)],
                "journal_id": invoice.journal_id.id,
                "company_id": invoice.company_id.id,
                **({"reason": reason} if reason else {}),
            }
        )
        wizard.refund_moves()
        return wizard.new_move_ids

    def test_credit_note_requires_reason(self):
        """A credit note without a FaturaCerto reason cannot be posted."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        credit = self._reverse_invoice(invoice)
        credit.ref = False
        self._ensure_doc_series(credit)
        transport = _FaturaCertoTransport()
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
            self.env.cr.savepoint(),
        ):
            credit.action_post()
        self.assertFalse(transport.posts())

    def test_credit_note_without_reason_rejected(self):
        """The reversal wizard's default reference is not a reason."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        credit = self._reverse_invoice(invoice)
        self._ensure_doc_series(credit)
        transport = _FaturaCertoTransport()
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
            self.env.cr.savepoint(),
        ):
            credit.action_post()
        self.assertFalse(transport.posts())

    def test_credit_note_references_original_lines(self):
        """Posting a credit note emits an NC bound to the original doc."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        original_linha = invoice.invoice_line_ids.l10n_pt_doc_line_id
        credit = self._reverse_invoice(invoice, reason="Returned goods")
        self.assertIn("Returned goods", credit.ref or "")
        retificaveis = {
            "documento": {"id": 501, "numero_completo": "FT FT2026A/1"},
            "linhas": [
                {
                    "id": original_linha,
                    "artigo_id": 900,
                    "quantidade": "2.000",
                    "quantidade_por_creditar": "2.000",
                    "taxa_iva": 23.0,
                }
            ],
        }

        def issue_nc(payload):
            echo = _FaturaCertoTransport()
            return echo._echo_document(payload, doc_id=502)

        transport = _FaturaCertoTransport(
            post_document=issue_nc, retificaveis=retificaveis
        )
        self._ensure_doc_series(credit)
        with patch("requests.request", side_effect=transport):
            credit.action_post()
        credit.invalidate_recordset()
        self.assertEqual(credit.state, "posted")
        self.assertEqual(credit.l10n_pt_doc_id, "502")
        self.assertTrue(credit.l10n_pt_doc_number.startswith("NC "))
        post_call = transport.posts()[-1]
        payload = post_call["json"]
        self.assertEqual(payload["serie_id"], 2)
        self.assertEqual(payload["documento_referenciado_id"], 501)
        self.assertEqual(payload["motivo"], "Returned goods")
        self.assertEqual(
            payload["data_emissao"],
            fields.Date.to_string(credit.invoice_date),
        )
        line = payload["linhas"][0]
        self.assertEqual(line["linha_referenciada_id"], original_linha)
        self.assertEqual(line["quantidade"], "2.000")
        self.assertEqual(line["taxa_iva"], "23.00")

    _ND_SERIES = (
        _series_entry("FT", 1),
        _series_entry("NC", 2),
        _series_entry("ND", 3),
    )

    def _debit_invoice(self, invoice, reason=None, copy_lines=True):
        wizard = self.env["account.debit.note"].create(
            {
                "move_ids": [Command.set(invoice.ids)],
                "journal_id": invoice.journal_id.id,
                "copy_lines": copy_lines,
                **({"reason": reason} if reason else {}),
            }
        )
        action = wizard.create_debit()
        return self.env["account.move"].browse(action["res_id"])

    def test_debit_note_references_original(self):
        """Posting a debit note emits an ND bound to the original doc."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        original_linha = invoice.invoice_line_ids.l10n_pt_doc_line_id
        debit = self._debit_invoice(invoice, reason="Extra hours")
        self.assertIn("Extra hours", debit.ref or "")
        retificaveis = {
            "documento": {"id": 501, "numero_completo": "FT FT2026A/1"},
            "linhas": [
                {
                    "id": original_linha,
                    "artigo_id": 900,
                    "quantidade": "2.000",
                    "quantidade_por_creditar": "2.000",
                    "taxa_iva": 23.0,
                }
            ],
        }

        def issue_nd(payload):
            echo = _FaturaCertoTransport(series=self._ND_SERIES)
            return echo._echo_document(payload, doc_id=502)

        transport = _FaturaCertoTransport(
            series=self._ND_SERIES,
            post_document=issue_nd,
            retificaveis=retificaveis,
        )
        self._ensure_doc_series(debit)
        with patch("requests.request", side_effect=transport):
            debit.action_post()
        debit.invalidate_recordset()
        self.assertEqual(debit.state, "posted")
        self.assertEqual(debit.l10n_pt_doc_id, "502")
        self.assertEqual(debit.l10n_pt_doc_type, "ND")
        self.assertTrue(debit.l10n_pt_doc_number.startswith("ND "))
        post_call = transport.posts()[-1]
        payload = post_call["json"]
        self.assertEqual(payload["serie_id"], 3)
        self.assertEqual(payload["documento_referenciado_id"], 501)
        self.assertEqual(payload["motivo"], "Extra hours")
        line = payload["linhas"][0]
        self.assertEqual(line["linha_referenciada_id"], original_linha)
        self.assertEqual(line["quantidade"], "2.000")
        self.assertEqual(line["taxa_iva"], "23.00")

    def test_debit_note_requires_reason(self):
        """A debit note left at the wizard's default reference has no
        reason and cannot be posted."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        debit = self._debit_invoice(invoice)
        self.assertEqual(debit.ref, invoice.name)
        self._ensure_doc_series(debit)
        transport = _FaturaCertoTransport(series=self._ND_SERIES)
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
            self.env.cr.savepoint(),
        ):
            debit.action_post()
        self.assertFalse(transport.posts("documentos"))

    def test_debit_note_quantity_not_capped(self):
        """Debit notes add a charge: a quantity above the original
        line's creditable amount still issues."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        original_linha = invoice.invoice_line_ids.l10n_pt_doc_line_id
        debit = self._debit_invoice(invoice, reason="Extra hours")
        debit.invoice_line_ids.quantity = 5
        retificaveis = {
            "documento": {"id": 501, "numero_completo": "FT FT2026A/1"},
            "linhas": [
                {
                    "id": original_linha,
                    "artigo_id": 900,
                    "quantidade": "2.000",
                    "quantidade_por_creditar": "2.000",
                    "taxa_iva": 23.0,
                }
            ],
        }

        def issue_nd(payload):
            echo = _FaturaCertoTransport(series=self._ND_SERIES)
            return echo._echo_document(payload, doc_id=502)

        transport = _FaturaCertoTransport(
            series=self._ND_SERIES,
            post_document=issue_nd,
            retificaveis=retificaveis,
        )
        self._ensure_doc_series(debit)
        with patch("requests.request", side_effect=transport):
            debit.action_post()
        debit.invalidate_recordset()
        self.assertEqual(debit.state, "posted")
        self.assertEqual(debit.l10n_pt_doc_id, "502")
        line = transport.posts("documentos")[-1]["json"]["linhas"][0]
        self.assertEqual(line["linha_referenciada_id"], original_linha)
        self.assertEqual(line["quantidade"], "5.000")

    def test_debit_note_on_credit_note_rejected(self):
        """A debit note can only reference a customer invoice."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        original_linha = invoice.invoice_line_ids.l10n_pt_doc_line_id
        credit = self._reverse_invoice(invoice, reason="Returned goods")
        retificaveis = {
            "documento": {"id": 501, "numero_completo": "FT FT2026A/1"},
            "linhas": [
                {
                    "id": original_linha,
                    "artigo_id": 900,
                    "quantidade": "2.000",
                    "quantidade_por_creditar": "2.000",
                    "taxa_iva": 23.0,
                }
            ],
        }

        def issue_nc(payload):
            echo = _FaturaCertoTransport()
            return echo._echo_document(payload, doc_id=502)

        nc_transport = _FaturaCertoTransport(
            post_document=issue_nc, retificaveis=retificaveis
        )
        self._ensure_doc_series(credit)
        with patch("requests.request", side_effect=nc_transport):
            credit.action_post()
        credit.invalidate_recordset()
        self.assertEqual(credit.l10n_pt_doc_id, "502")

        debit = self._debit_invoice(credit, reason="Cancel the credit")
        self._ensure_doc_series(debit)
        transport = _FaturaCertoTransport(series=self._ND_SERIES)
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
            self.env.cr.savepoint(),
        ):
            debit.action_post()
        self.assertFalse(transport.posts("documentos"))

    def test_credit_note_disambiguates_repeated_products(self):
        """An invoice repeating the same product on two lines credits
        each original remote line once, in document order."""
        invoice = self._make_invoice(
            lines=[
                Command.create(
                    {
                        "product_id": self.product_a.id,
                        "name": "First",
                        "quantity": 1,
                        "price_unit": 10.0,
                        "tax_ids": [Command.set([self.tax_23.id])],
                        "sequence": 1,
                    }
                ),
                Command.create(
                    {
                        "product_id": self.product_a.id,
                        "name": "Second",
                        "quantity": 1,
                        "price_unit": 20.0,
                        "tax_ids": [Command.set([self.tax_23.id])],
                        "sequence": 2,
                    }
                ),
            ]
        )
        self._post_invoice(invoice)
        remote_ids = invoice.invoice_line_ids.sorted(
            key=lambda line: (line.sequence, line.id)
        ).mapped("l10n_pt_doc_line_id")
        retificaveis = {
            "documento": {"id": 501, "numero_completo": "FT FT2026A/1"},
            "linhas": [
                {
                    "id": remote_id,
                    "artigo_id": 900 + index,
                    "quantidade": "1.000",
                    "quantidade_por_creditar": "1.000",
                    "taxa_iva": 23.0,
                }
                for index, remote_id in enumerate(remote_ids, start=1)
            ],
        }

        def issue_nc(payload):
            echo = _FaturaCertoTransport()
            return echo._echo_document(payload, doc_id=502)

        transport = _FaturaCertoTransport(
            post_document=issue_nc, retificaveis=retificaveis
        )
        credit = self._reverse_invoice(invoice, reason="Returned goods")
        self._ensure_doc_series(credit)
        with patch("requests.request", side_effect=transport):
            credit.action_post()
        credit.invalidate_recordset()
        self.assertEqual(credit.state, "posted")
        referenced = [
            line["linha_referenciada_id"]
            for line in transport.posts("documentos")[-1]["json"]["linhas"]
        ]
        self.assertEqual(referenced, list(remote_ids))

    def test_identified_partner_is_upserted(self):
        """A partner with a PT tax ID is synced as a FaturaCerto client."""
        partner = self.env["res.partner"].create(
            {
                "name": "Acme Lda",
                "vat": "PT 552 091 561",
                "country_id": self.env.ref("base.pt").id,
            }
        )
        invoice = self._make_invoice(partner=partner)
        transport = self._post_invoice(invoice)
        client_call = next(
            call for call in transport.calls if call["url"].endswith("/api/v1/clientes")
        )
        self.assertEqual(client_call["json"]["nif"], "552091561")
        self.assertEqual(client_call["json"]["pais"], "PT")
        payload = transport.posts("documentos")[-1]["json"]
        self.assertEqual(payload["cliente_id"], 77)

    def test_partner_without_vat_gets_anonymous_client(self):
        """A NIF-less partner is synced as a dedicated client so the
        invoice carries its name and address; later invoices refresh the
        same remote client via PATCH instead of duplicating it."""
        partner = self.env["res.partner"].create(
            {
                "name": "Walk-in Customer",
                "street": "Rua Augusta, 1",
                "city": "Lisboa",
                "zip": "1100-053",
                "country_id": self.env.ref("base.pt").id,
            }
        )
        invoice = self._make_invoice(partner=partner)
        transport = self._post_invoice(invoice)
        client_call = next(
            call for call in transport.calls if call["url"].endswith("/api/v1/clientes")
        )
        self.assertEqual(client_call["method"], "POST")
        self.assertNotIn("nif", client_call["json"])
        self.assertEqual(client_call["json"]["nome"], "Walk-in Customer")
        self.assertEqual(client_call["json"]["pais"], "PT")
        self.assertEqual(client_call["json"]["morada"], "Rua Augusta, 1")
        self.assertEqual(client_call["json"]["codigo_postal"], "1100-053")
        self.assertEqual(client_call["json"]["localidade"], "Lisboa")
        payload = transport.posts("documentos")[-1]["json"]
        self.assertEqual(payload["cliente_id"], 77)
        self.assertEqual(
            partner.with_company(self.company).l10n_pt_faturacerto_cliente_id, 77
        )

        # The stored id is refreshed with PATCH — the API never
        # deduplicates NIF-less clients, so a second POST would
        # duplicate the customer.
        def issue(doc_id, prefix):
            def _post(payload):
                echo = _FaturaCertoTransport()
                return echo._echo_document(payload, doc_id=doc_id, serie_prefix=prefix)

            return _post

        invoice2 = self._make_invoice(partner=partner)
        transport2 = _FaturaCertoTransport(post_document=issue(502, "FT2026B"))
        self._post_invoice(invoice2, transport2)
        patch_call = next(
            call for call in transport2.calls if call["method"] == "PATCH"
        )
        self.assertTrue(patch_call["url"].endswith("/api/v1/clientes/77"))
        self.assertFalse(
            any(
                call["method"] == "POST" and call["url"].endswith("/api/v1/clientes")
                for call in transport2.calls
            )
        )
        self.assertEqual(transport2.posts("documentos")[-1]["json"]["cliente_id"], 77)

        # A remote client that no longer exists is recreated.
        transport3 = _FaturaCertoTransport(
            patch_status=404,
            patch_client={"message": "Not found"},
            post_document=issue(503, "FT2026C"),
        )
        invoice3 = self._make_invoice(partner=partner)
        self._ensure_doc_series(invoice3)
        with patch("requests.request", side_effect=transport3):
            invoice3.action_post()
        self.assertTrue(
            any(
                call["method"] == "POST" and call["url"].endswith("/api/v1/clientes")
                for call in transport3.calls
            )
        )
        invoice3.invalidate_recordset()
        self.assertEqual(invoice3.state, "posted")
        self.assertEqual(transport3.posts("documentos")[-1]["json"]["cliente_id"], 77)

    def test_consumer_final_vat_gets_anonymous_client(self):
        """The Consumidor Final tax ID is not a real NIF: the partner
        still gets its own NIF-less client instead of collapsing into a
        shared one through the NIF upsert."""
        partner = self.env["res.partner"].create(
            {
                "name": "Final Consumer Lda",
                "vat": "PT999999990",
                "country_id": self.env.ref("base.pt").id,
            }
        )
        invoice = self._make_invoice(partner=partner)
        transport = self._post_invoice(invoice)
        client_call = next(
            call for call in transport.calls if call["url"].endswith("/api/v1/clientes")
        )
        self.assertNotIn("nif", client_call["json"])
        self.assertEqual(transport.posts("documentos")[-1]["json"]["cliente_id"], 77)

    def _zero_sale_tax(self):
        return self.env["account.tax"].search(
            [
                ("company_id", "=", self.company.id),
                ("type_tax_use", "=", "sale"),
                ("amount_type", "=", "percent"),
                ("amount", "=", 0.0),
            ],
            limit=1,
        )

    def test_zero_tax_requires_exemption_code(self):
        """A 0% line without an exemption code blocks the posting."""
        exempt_tax = self._zero_sale_tax()
        self.assertTrue(exempt_tax)
        invoice = self._make_invoice(tax_ids=[Command.set([exempt_tax.id])])
        self._ensure_doc_series(invoice)
        transport = _FaturaCertoTransport()
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
            self.env.cr.savepoint(),
        ):
            invoice.action_post()
        self.assertFalse(transport.posts("documentos"))

    def test_zero_tax_sends_exemption_code(self):
        """A configured exemption code reaches the issued line."""
        exempt_tax = self._zero_sale_tax()
        self.assertTrue(exempt_tax)
        exempt_tax.l10n_pt_tax_exemption_reason = "M07"
        invoice = self._make_invoice(tax_ids=[Command.set([exempt_tax.id])])
        transport = self._post_invoice(invoice)
        payload = transport.posts("documentos")[-1]["json"]
        line = payload["linhas"][0]
        self.assertEqual(line["taxa_iva"], "0.00")
        self.assertEqual(line["motivo_isencao"], "M07")

    def test_sync_document_series_mirrors_remote_series(self):
        """Syncing mirrors remote series; mirrors start active, keep
        their flag on resync, and deactivate when they disappear."""
        # Production rules apply: AT communication is required.
        self.company.l10n_pt_faturacerto_environment = "production"
        series = self._sync_series(
            series=[
                _series_entry("FT", 11, codigo="FT2026A"),
                _series_entry("FT", 12, codigo="FT2026B", ano=2026),
                _series_entry("FT", 13, codigo="FTOLD", comunicada=False),
                _series_entry("FT", 14, codigo="FTFIN", estado_at="F"),
                _series_entry("FT", 15, codigo="FT2020A", ano=2020),
                _series_entry("NC", 2),
            ]
        )
        self.assertEqual(len(series), 6)
        ft_b = series.filtered(lambda s: s.remote_code == "12")
        self.assertEqual(ft_b.code, "FT2026B")
        self.assertEqual(ft_b.doc_type, "FT")
        self.assertEqual(ft_b.name, "FT2026B (2026)")
        self.assertEqual(ft_b.metadata["codigo"], "FT2026B")
        # Every mirrored series starts active, even ones the remote
        # side does not consider issuable today.
        self.assertTrue(all(series.mapped("active")))

        # A second sync updates mirrors in place without touching
        # ``active``, and deactivates series missing from the response.
        series.filtered(lambda s: s.remote_code == "12").active = False
        series = self._sync_series(
            series=[
                _series_entry("FT", 11, codigo="FT2026A"),
                _series_entry("FT", 12, codigo="FT2026B", ano=2026),
                _series_entry("NC", 2),
            ]
        )
        self.assertEqual(len(series), 6)
        # Still listed remotely: the stored flag is honored.
        self.assertFalse(series.filtered(lambda s: s.remote_code == "12").active)
        self.assertTrue(series.filtered(lambda s: s.remote_code == "11").active)
        # Gone from the response: deactivated.
        for remote_code in ("13", "14", "15"):
            self.assertFalse(
                series.filtered(lambda s, c=remote_code: s.remote_code == c).active
            )

    def test_settings_sync_series_button(self):
        """The settings Sync Series button mirrors the remote series
        for the configured company and reports the written count."""
        settings = self.env["res.config.settings"].create({})
        transport = _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            action = settings.action_l10n_pt_faturacerto_sync_series()
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(action["params"]["type"], "success")
        paths = [call["url"].split("/api/v1/", 1)[-1] for call in transport.calls]
        self.assertEqual(paths, ["series"])
        series = self.env["l10n_pt.fiscal.series"].search(
            [("provider_code", "=", "faturacerto")]
        )
        self.assertEqual(len(series), 2)

    def test_sync_pdf_settings_pushes_iban(self):
        """Sync PDF Settings PATCHes ``pdf_iban`` on the FaturaCerto
        empresa — only possible with a partner token (Company ID)."""
        self.company.l10n_pt_faturacerto_empresa_id = 5
        self.company.l10n_pt_faturacerto_pdf_iban = "PT50 0000 0000 0000 0000 0000 0"
        settings = self.env["res.config.settings"].create({})
        transport = _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            action = settings.action_l10n_pt_faturacerto_sync_pdf()
        self.assertEqual(action["params"]["type"], "success")
        patch_calls = [
            call
            for call in transport.calls
            if call["method"] == "PATCH" and "parceiro/empresas" in call["url"]
        ]
        self.assertEqual(len(patch_calls), 1)
        self.assertTrue(patch_calls[0]["url"].endswith("/parceiro/empresas/5"))
        # Whitespace is stripped before sending.
        self.assertEqual(
            patch_calls[0]["json"]["pdf_iban"], "PT50000000000000000000000"
        )

    def test_sync_pdf_settings_requires_partner_token(self):
        """Without a Company ID (company token) the PDF sync refuses:
        the IBAN can only be set in the FaturaCerto portal."""
        self.company.l10n_pt_faturacerto_empresa_id = False
        settings = self.env["res.config.settings"].create({})
        with self.assertRaises(UserError):
            settings.action_l10n_pt_faturacerto_sync_pdf()

    def test_log_requests_flag_records_comm_details(self):
        """With the debug flag on, API calls are written to the log."""
        self.company.l10n_pt_faturacerto_log_requests = True
        transport = _FaturaCertoTransport()
        logger_name = (
            "odoo.addons.l10n_pt_account_faturacerto.models."
            "l10n_pt_fiscal_provider_faturacerto"
        )
        with (
            patch("requests.request", side_effect=transport),
            self.assertLogs(logger_name, level="INFO") as logs,
        ):
            self.faturacerto_record._sync_document_series()
        lines = [line for line in logs.output if "FaturaCerto" in line]
        self.assertTrue(any("params=" in line for line in lines))
        self.assertTrue(any("-> HTTP 200" in line for line in lines))

    def test_requests_not_logged_by_default(self):
        """Without the debug flag, API calls stay out of the log."""
        transport = _FaturaCertoTransport()
        logger_name = (
            "odoo.addons.l10n_pt_account_faturacerto.models."
            "l10n_pt_fiscal_provider_faturacerto"
        )
        with (
            patch("requests.request", side_effect=transport),
            self.assertNoLogs(logger_name, level="INFO"),
        ):
            self.faturacerto_record._sync_document_series()

    def test_journal_pinned_series_is_used(self):
        """A series pinned on the journal selects that series."""
        remote_series = [
            _series_entry("FT", 11, codigo="FT2026A"),
            _series_entry("FT", 12, codigo="FT2026B", ano=2026),
            _series_entry("NC", 2),
            _series_entry("RG", 3),
        ]
        series = self._sync_series(series=remote_series)
        self.sale_journal.l10n_pt_doc_series_invoice_id = series.filtered(
            lambda s: s.remote_code == "12"
        )
        transport = _FaturaCertoTransport(series=remote_series)
        invoice = self._make_invoice()
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        payload = transport.posts("documentos")[-1]["json"]
        self.assertEqual(payload["serie_id"], 12)

    def test_document_series_overrides_journal_default(self):
        """A series chosen on the invoice beats the journal pin."""
        remote_series = [
            _series_entry("FT", 11, codigo="FT2026A"),
            _series_entry("FT", 12, codigo="FT2026B", ano=2026),
            _series_entry("NC", 2),
            _series_entry("RG", 3),
        ]
        series = self._sync_series(series=remote_series)
        self.sale_journal.l10n_pt_doc_series_invoice_id = series.filtered(
            lambda s: s.remote_code == "12"
        )
        transport = _FaturaCertoTransport(series=remote_series)
        invoice = self._make_invoice()
        invoice.l10n_pt_doc_series_id = series.filtered(lambda s: s.remote_code == "11")
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        payload = transport.posts("documentos")[-1]["json"]
        self.assertEqual(payload["serie_id"], 11)

    def test_document_series_picker_follows_journal_provider(self):
        """The series picker only needs the journal's provider set —
        not a fully available provider — and stays visible for a
        stored pick after the provider leaves the journal."""
        series = self._sync_series()
        invoice = self._make_invoice()
        picked = self._make_invoice()
        picked.l10n_pt_doc_series_id = series[:1]
        # Issuance unavailable (no API key) but the journal still has
        # a provider: the picker stays visible.
        self.company.l10n_pt_faturacerto_api_key = False
        invoice.invalidate_recordset()
        self.assertFalse(invoice.l10n_pt_doc_enabled)
        self.assertTrue(invoice.l10n_pt_doc_series_enabled)
        self.company.l10n_pt_faturacerto_api_key = "TEST-API-KEY"
        # Provider removed from the journal: the picker hides, except
        # on the document that already carries a pick.
        self.sale_journal.l10n_pt_doc_provider_id = False
        invoice.invalidate_recordset()
        picked.invalidate_recordset()
        try:
            self.assertFalse(invoice.l10n_pt_doc_series_enabled)
            self.assertTrue(picked.l10n_pt_doc_series_enabled)
        finally:
            self.sale_journal.l10n_pt_doc_provider_id = self.faturacerto_record.id

    def test_confirm_requires_document_series(self):
        """A provider-managed journal blocks confirm while the Document
        Series field is empty — issuance never auto-resolves silently."""
        invoice = self._make_invoice()
        self.assertFalse(invoice.l10n_pt_doc_series_id)
        transport = _FaturaCertoTransport()
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
        ):
            invoice.action_post()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "draft")
        self.assertFalse(transport.calls)

    def test_journal_pin_prefills_document_series(self):
        """The journal's series pin defaults the picker on new drafts;
        the user can still change it before confirming."""
        series = self._sync_series()
        ft_series = series.filtered(lambda s: s.remote_code == "1")
        self.sale_journal.l10n_pt_doc_series_invoice_id = ft_series
        invoice = self._make_invoice()
        self.assertEqual(invoice.l10n_pt_doc_series_id, ft_series)

    def test_fr_series_pick_turns_invoice_into_invoice_receipt(self):
        """Picking an FR (invoice-receipt) series derives the FR
        document type and issues on that series — FR is the
        paid-at-issuance alternative to FT."""
        remote_series = [
            _series_entry("FT", 11, codigo="FT2026A"),
            _series_entry("FR", 12, codigo="FR2026A"),
            _series_entry("NC", 2),
        ]
        series = self._sync_series(series=remote_series)
        transport = _FaturaCertoTransport(series=remote_series)
        invoice = self._make_invoice()
        invoice.l10n_pt_doc_series_id = series.filtered(lambda s: s.doc_type == "FR")
        self.assertEqual(invoice.l10n_pt_doc_type, "FR")
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        payload = transport.posts("documentos")[-1]["json"]
        self.assertEqual(payload["serie_id"], 12)
        self.assertEqual(invoice.l10n_pt_doc_number, "FR FR2026A/1")
        self.assertEqual(invoice.name, "FR FR2026A/1")

    def test_unsupported_document_type_rejects_posting(self):
        """A series for a document type outside the issued set fails
        before any remote call instead of silently issuing as FT."""
        series = self._sync_series(
            series=[
                _series_entry("FT", 1),
                _series_entry("NC", 2),
                _series_entry("GT", 21, codigo="GT2026A"),
            ]
        )
        transport = _FaturaCertoTransport()
        invoice = self._make_invoice()
        invoice.l10n_pt_doc_series_id = series.filtered(lambda s: s.doc_type == "GT")
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
        ):
            invoice.action_post()
        self.assertFalse(transport.calls)

    def test_stale_document_series_rejects_posting(self):
        """A mirrored series no longer issuable remotely blocks posting."""
        series = self._sync_series()
        invoice = self._make_invoice()
        invoice.l10n_pt_doc_series_id = series.filtered(lambda s: s.remote_code == "1")
        transport = _FaturaCertoTransport(
            series=[
                _series_entry("FT", 1, encerrada=True),
                _series_entry("NC", 2),
                _series_entry("RG", 3),
            ]
        )
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
        ):
            invoice.action_post()
        self.assertFalse(transport.posts("documentos"))

    def test_sandbox_series_issues_without_at_communication(self):
        """Sandbox series are issuable without AT communication."""
        remote_series = [
            _series_entry("FT", 11, codigo="FT2026A", comunicada=False),
            _series_entry("NC", 2, comunicada=False),
        ]
        series = self._sync_series(series=remote_series)
        self.assertTrue(series.filtered(lambda s: s.remote_code == "11").active)
        transport = _FaturaCertoTransport(series=remote_series)
        invoice = self._make_invoice()
        invoice.l10n_pt_doc_series_id = series.filtered(lambda s: s.remote_code == "11")
        self._post_invoice(invoice, transport)
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")
        self.assertTrue(invoice.l10n_pt_doc_id)

    def test_line_without_name_sends_product_description(self):
        """A line with an empty name falls back to the product name."""
        invoice = self._make_invoice(
            lines=[
                Command.create(
                    {
                        "product_id": self.product_a.id,
                        "name": "",
                        "quantity": 1,
                        "price_unit": 10.0,
                        "tax_ids": [Command.set([self.tax_23.id])],
                    }
                )
            ]
        )
        transport = self._post_invoice(invoice)
        descricao = transport.posts("documentos")[-1]["json"]["linhas"][0]["descricao"]
        self.assertTrue(descricao)

    def test_text_lines_issue_on_dummy_article(self):
        """Notes and section headers become zero-price lines on the
        ``_TEXTO_`` catalog article; sections are wrapped in asterisks."""
        invoice = self._make_invoice(
            lines=[
                Command.create(
                    {
                        "display_type": "line_section",
                        "name": "Serviços",
                        "sequence": 1,
                    }
                ),
                Command.create(
                    {
                        "product_id": self.product_a.id,
                        "name": "Widget",
                        "quantity": 1,
                        "price_unit": 10.0,
                        "tax_ids": [Command.set([self.tax_23.id])],
                        "sequence": 2,
                    }
                ),
                Command.create(
                    {
                        "display_type": "line_note",
                        "name": "Pagamento a 30 dias",
                        "sequence": 3,
                    }
                ),
            ]
        )
        transport = self._post_invoice(invoice)
        linhas = transport.posts("documentos")[-1]["json"]["linhas"]
        self.assertEqual(len(linhas), 3)
        section, product, note = linhas
        self.assertEqual(section["descricao"], "**** Serviços ****")
        self.assertEqual(note["descricao"], "Pagamento a 30 dias")
        for text_line in (section, note):
            self.assertEqual(text_line["quantidade"], "1.000")
            self.assertEqual(text_line["preco_unitario_centimos"], 0)
            self.assertEqual(text_line["taxa_iva"], "23.00")
        # Both text lines share the dummy article, created once.
        self.assertEqual(section["artigo_id"], note["artigo_id"])
        self.assertNotEqual(section["artigo_id"], product["artigo_id"])
        artigo_calls = [
            call
            for call in transport.calls
            if call["url"].endswith("/api/v1/artigos/obter-ou-criar")
        ]
        self.assertEqual(len(artigo_calls), 2)
        dummy_call = next(
            call for call in artigo_calls if call["json"]["referencia"] == "_TEXTO_"
        )
        self.assertEqual(dummy_call["json"]["tipo"], "servico")
        self.assertEqual(dummy_call["json"]["preco_unitario_centimos"], 0)

    def test_lines_issue_in_document_sequence_order(self):
        """Remote linhas follow the invoice line sequence: a line moved
        to the top in the form is issued first even though it was
        created last."""
        alpha = Command.create(
            {
                "product_id": self.product_a.id,
                "name": "Alpha",
                "quantity": 1,
                "price_unit": 10.0,
                "tax_ids": [Command.set([self.tax_23.id])],
            }
        )
        beta = Command.create(
            {
                "product_id": self.product_a.id,
                "name": "Beta",
                "quantity": 1,
                "price_unit": 20.0,
                "tax_ids": [Command.set([self.tax_23.id])],
            }
        )
        invoice = self._make_invoice(lines=[alpha, beta])
        beta_line = invoice.invoice_line_ids.filtered(lambda l: l.name == "Beta")
        alpha_line = invoice.invoice_line_ids.filtered(lambda l: l.name == "Alpha")
        beta_line.sequence = alpha_line.sequence - 1
        transport = self._post_invoice(invoice)
        descricoes = [
            line["descricao"]
            for line in transport.posts("documentos")[-1]["json"]["linhas"]
        ]
        self.assertEqual(descricoes, ["Beta", "Alpha"])

    def test_line_without_any_description_rejects_posting(self):
        """A product line with no name and no product fails before any
        remote call instead of hitting an API 422."""
        invoice = self._make_invoice(
            lines=[
                Command.create(
                    {
                        "display_type": "product",
                        "name": "",
                        "quantity": 1,
                        "price_unit": 10.0,
                        "tax_ids": [Command.set([self.tax_23.id])],
                    }
                )
            ]
        )
        self._ensure_doc_series(invoice)
        transport = _FaturaCertoTransport()
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
        ):
            invoice.action_post()
        self.assertFalse(transport.calls)

    def test_remote_mismatch_rejects_posting(self):
        """A remote document with wrong totals blocks the posting."""

        def bad_document(payload):
            data = _FaturaCertoTransport()._echo_document(payload)
            data["data"]["total_centimos"] += 1
            return data

        transport = _FaturaCertoTransport(post_document=bad_document)
        invoice = self._make_invoice()
        self._ensure_doc_series(invoice)
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
            self.env.cr.savepoint(),
        ):
            invoice.action_post()
        invoice.invalidate_recordset()
        self.assertFalse(invoice.l10n_pt_doc_id)

    def test_pdf_failure_keeps_issued_document(self):
        """A PDF outage does not undo an issued document."""
        transport = _FaturaCertoTransport(pdf_status=404, pdf=b"")
        invoice = self._make_invoice()
        self._ensure_doc_series(invoice)
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")
        self.assertEqual(invoice.l10n_pt_doc_id, "501")
        self.assertFalse(invoice.invoice_pdf_report_id)

    def test_cancel_voids_faturacerto_document(self):
        """Cancelling the invoice annuls the FaturaCerto document first
        and keeps the reason and actor on the invoice."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            invoice.with_context(
                l10n_pt_doc_cancel_reason="Emitida por engano"
            ).button_cancel()
        anular_calls = [
            call
            for call in transport.calls
            if call["url"].endswith("/api/v1/documentos/501/anular")
        ]
        self.assertEqual(len(anular_calls), 1)
        self.assertEqual(anular_calls[0]["method"], "POST")
        self.assertTrue(anular_calls[0]["json"]["motivo"])
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "cancel")
        # The fiscal registry mirrors the remote annulment.
        document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search([("related_ref", "=", f"{invoice._name},{invoice.id}")])
        )
        self.assertEqual(document.state, "cancel")
        # The cancel audit trail records reason, actor and date.
        self.assertEqual(invoice.l10n_pt_doc_cancel_reason, "Emitida por engano")
        self.assertEqual(invoice.l10n_pt_doc_cancelled_by, self.env.user)
        self.assertTrue(invoice.l10n_pt_doc_cancelled_date)

    def test_cancel_refreshes_stored_pdf(self):
        """Annulment regenerates the provider PDF; the stored copy is
        refreshed so prints show the cancelled state."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        issued_pdf = invoice.invoice_pdf_report_id
        annulled_pdf = PDF_BYTES + b"\n% annulled copy"
        transport = _FaturaCertoTransport(pdf=annulled_pdf)
        with patch("requests.request", side_effect=transport):
            invoice.button_cancel()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "cancel")
        # The cancel stores the annulled copy as a new plain
        # attachment on the registry row: visible in the attachment
        # list and promoted to the record's main attachment so the
        # form preview shows it.
        document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search([("related_ref", "=", f"{invoice._name},{invoice.id}")])
        )
        self.assertEqual(document.state, "cancel")
        self.assertFalse(document.pdf_attachment_id.res_field)
        self.assertEqual(bytes(document.pdf_attachment_id.raw), annulled_pdf)
        self.assertIn(document.pdf_attachment_id, invoice.attachment_ids)
        self.assertEqual(invoice.message_main_attachment_id, document.pdf_attachment_id)
        # The issued-version PDF is preserved untouched.
        self.assertTrue(issued_pdf.exists())
        self.assertEqual(bytes(issued_pdf.raw), PDF_BYTES)
        # Printing a cancelled invoice still streams the provider PDF —
        # the annulled copy — instead of rendering an uncertified
        # QWeb invoice.
        self.assertEqual(
            invoice._l10n_pt_report_pdf_attachment(),
            document.pdf_attachment_id,
        )
        pdf_calls = [call for call in transport.calls if call["url"].endswith("/pdf")]
        self.assertTrue(pdf_calls)

    def test_cancel_skipped_when_document_already_anulado(self):
        """An already-annulled remote document does not block the cancel."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = _FaturaCertoTransport(
            get_document=lambda remote_id: {"data": {"id": 501, "estado": "anulado"}}
        )
        with patch("requests.request", side_effect=transport):
            invoice.button_cancel()
        self.assertFalse(
            [call for call in transport.calls if call["url"].endswith("/anular")]
        )
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "cancel")
        document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search([("related_ref", "=", f"{invoice._name},{invoice.id}")])
        )
        self.assertEqual(document.state, "cancel")

    def test_cancel_blocked_when_faturacerto_refuses(self):
        """A refused annulment keeps the invoice posted."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = _FaturaCertoTransport(
            anular_status=422,
            post_anular={
                "message": "documento ja pago ou retificado nao se anula",
                "errors": {"documento": ["nao pode ser anulado"]},
            },
        )
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
        ):
            invoice.button_cancel()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")

    def test_cancel_wizard_sends_user_reason(self):
        """The cancel wizard forwards the user's motivo to /anular."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        wizard = self.env["l10n_pt.move.cancel"].create(
            {
                "move_ids": [Command.set(invoice.ids)],
                "reason": "Emitido por engano",
            }
        )
        transport = _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            wizard.action_cancel()
        anular_call = next(
            call
            for call in transport.calls
            if call["url"].endswith("/api/v1/documentos/501/anular")
        )
        self.assertEqual(anular_call["json"]["motivo"], "Emitido por engano")
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "cancel")

    # -- Payment receipts (RG) ----------------------------------------------

    def _ensure_receipt_series(self):
        """Pick a local RG series, like a user would on the wizard.

        Confirming a payment that settles issued invoices requires the
        Receipt Series field; tests that do not exercise series
        resolution get the mirror matching the stub's remote RG id.
        """
        series = self.env["l10n_pt.fiscal.series"].search(
            [
                ("provider_id", "=", self.faturacerto_record.id),
                ("company_id", "=", self.company.id),
                ("doc_type", "=", "RG"),
                ("remote_code", "=", "3"),
            ],
            limit=1,
        )
        if not series:
            series = self.env["l10n_pt.fiscal.series"].create(
                {
                    "provider_id": self.faturacerto_record.id,
                    "company_id": self.company.id,
                    "remote_code": "3",
                    "code": "RG2026A",
                    "doc_type": "RG",
                    "name": "RG2026A (2026)",
                }
            )
        return series

    def _pay(self, invoices, transport, amount=None, group=False, series=None):
        """Register and post a payment settling ``invoices``.

        The register wizard posts the payment before reconciling it;
        the receipt is issued when the partial reconciles link the
        payment to the issued invoices, inside this call. ``group``
        maps to the wizard's Group Payments option: without it each
        invoice gets its own payment. ``series`` is the Receipt Series
        pick on the wizard's fiscal tab; ``False`` leaves it empty.
        """
        wizard = (
            self.env["account.payment.register"]
            .with_context(
                active_model="account.move",
                active_ids=invoices.ids,
            )
            .create({})
        )
        if amount is not None:
            wizard.amount = amount
        if group:
            wizard.group_payment = True
        if series is None:
            series = self._ensure_receipt_series()
        if series:
            wizard.l10n_pt_doc_series_id = series
        with patch("requests.request", side_effect=transport):
            wizard.with_context(dont_redirect_to_payments=True).action_create_payments()
        return self.env["account.payment"].search(
            [("partner_id", "=", invoices[0].partner_id.id)],
            order="id desc",
            limit=1,
        )

    def _receipt_transport(self, **kwargs):
        """Transport serving an issuable RG series for receipt tests."""
        return _FaturaCertoTransport(series=[_series_entry("RG", 3)], **kwargs)

    def test_payment_issues_receipt_for_settled_invoice(self):
        """Paying an issued invoice receipts it through POST /recibos."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = self._receipt_transport()
        payment = self._pay(invoice, transport)
        payment.invalidate_recordset()
        self.assertIn(payment.state, ("paid", "reconciled"))
        self.assertTrue(payment.l10n_pt_doc_id)
        self.assertTrue(payment.l10n_pt_doc_number.startswith("RG "))
        payload = transport.posts("recibos")[-1]["json"]
        self.assertEqual(payload["serie_id"], 3)
        self.assertEqual(payload["documento_id"], 501)
        self.assertEqual(payload["valor_centimos"], int(invoice.amount_total * 100))
        self.assertEqual(payload["metodo"], "transferencia")
        self.assertEqual(payload["data_pagamento"], fields.Date.to_string(payment.date))
        self.assertTrue(payload["referencia_externa"].startswith("ODOO-"))
        fiscal_document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search([("related_ref", "=", f"{payment._name},{payment.id}")])
        )
        self.assertEqual(fiscal_document.document_kind, "receipt")
        self.assertEqual(fiscal_document.doc_type, "RG")
        # The receipt PDF was fetched and cached on the registry row.
        self.assertTrue(fiscal_document.pdf_attachment_id)
        self.assertTrue(
            any("recibos/601/pdf" in call["url"] for call in transport.calls)
        )

    def test_payment_receipt_covers_several_invoices(self):
        """One payment settling two invoices issues a single multi-doc
        receipt with the per-document applied amounts."""
        invoice1 = self._make_invoice()
        invoice2 = self._make_invoice()
        self._post_invoice(invoice1)
        transport2 = _FaturaCertoTransport()
        transport2.post_document = lambda payload: transport2._echo_document(
            payload, doc_id=502
        )
        self._post_invoice(invoice2, transport2)
        transport = self._receipt_transport()
        payment = self._pay(invoice1 | invoice2, transport, group=True)
        payment.invalidate_recordset()
        self.assertTrue(payment.l10n_pt_doc_id)
        payload = transport.posts("recibos")[-1]["json"]
        self.assertNotIn("documento_id", payload)
        documents = {entry["id"]: entry for entry in payload["documentos"]}
        self.assertEqual(
            set(documents),
            {int(invoice1.l10n_pt_doc_id), int(invoice2.l10n_pt_doc_id)},
        )
        for remote_id, entry in documents.items():
            invoice = (
                invoice1 if remote_id == int(invoice1.l10n_pt_doc_id) else invoice2
            )
            self.assertEqual(entry["valor_centimos"], int(invoice.amount_total * 100))

    def test_partial_payment_receipts_applied_amount(self):
        """A partial payment receipts only the amount applied to the
        invoice, not the invoice total."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = self._receipt_transport()
        payment = self._pay(invoice, transport, amount=50)
        payment.invalidate_recordset()
        self.assertTrue(payment.l10n_pt_doc_id)
        payload = transport.posts("recibos")[-1]["json"]
        self.assertEqual(payload["documento_id"], 501)
        self.assertEqual(payload["valor_centimos"], 5000)

    def test_payment_without_fiscal_invoice_issues_no_receipt(self):
        """A payment settling an invoice without a fiscal document
        posts and reconciles without any FaturaCerto call."""
        journal = self.env["account.journal"].search(
            [("type", "=", "sale"), ("id", "!=", self.sale_journal.id)], limit=1
        )
        if not journal:
            self.skipTest("No second sale journal available")
        invoice = self._make_invoice(journal=journal)
        transport = _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        invoice.invalidate_recordset()
        self.assertFalse(invoice.l10n_pt_doc_id)
        payment = self._pay(invoice, transport)
        payment.invalidate_recordset()
        self.assertFalse(payment.l10n_pt_doc_id)
        self.assertFalse(transport.posts("recibos"))

    def test_fr_invoice_cannot_be_receipted(self):
        """An FR invoice is paid at issuance; a payment settling it
        gets no receipt and reconciles normally."""
        remote_series = [
            _series_entry("FR", 12, codigo="FR2026A"),
        ]
        series = self._sync_series(series=remote_series)
        invoice = self._make_invoice()
        invoice.l10n_pt_doc_series_id = series
        transport = _FaturaCertoTransport(series=remote_series)
        self._post_invoice(invoice, transport)
        invoice.invalidate_recordset()
        self.assertEqual(invoice.l10n_pt_doc_type, "FR")
        payment = self._pay(invoice, transport)
        payment.invalidate_recordset()
        self.assertFalse(payment.l10n_pt_doc_id)
        self.assertFalse(transport.posts("recibos"))

    def test_payment_register_wizard_sets_receipt_series(self):
        """The Pay wizard's Receipt Series pick lands on the payment and
        drives the receipt's serie_id."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        series = self._sync_series(
            series=[
                _series_entry("FT", 1),
                _series_entry("NC", 2),
                _series_entry("RG", 3),
                _series_entry("RG", 4, codigo="RG2026B"),
            ]
        ).filtered(lambda s: s.doc_type == "RG")
        picked = series.filtered(lambda s: s.remote_code == "4")
        self.assertTrue(picked)
        remote_series = [
            _series_entry("RG", 3),
            _series_entry("RG", 4, codigo="RG2026B"),
        ]
        transport = _FaturaCertoTransport(series=remote_series)
        payment = self._pay(invoice, transport, series=picked)
        payment.invalidate_recordset()
        self.assertEqual(payment.l10n_pt_doc_series_id, picked)
        payload = transport.posts("recibos")[-1]["json"]
        self.assertEqual(payload["serie_id"], 4)

    def test_journal_receipt_pin_prefills_wizard_series(self):
        """The fiscal journal's receipt pin prefills the wizard's
        Receipt Series — in default_get so the popup shows it, and in
        create for paths that skip default_get."""
        series = self._ensure_receipt_series()
        self.sale_journal.l10n_pt_doc_series_receipt_id = series
        invoice = self._make_invoice()
        context = {"active_model": "account.move", "active_ids": invoice.ids}
        defaults = (
            self.env["account.payment.register"]
            .with_context(**context)
            .default_get(["l10n_pt_doc_series_id"])
        )
        self.assertEqual(defaults.get("l10n_pt_doc_series_id"), series.id)
        wizard = self.env["account.payment.register"].with_context(**context).create({})
        self.assertTrue(wizard.l10n_pt_doc_series_enabled)
        self.assertEqual(wizard.l10n_pt_doc_series_id, series)

    def test_payment_requires_receipt_series(self):
        """A payment settling an issued invoice cannot post without a
        Receipt Series pick; nothing is created or reconciled."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = self._receipt_transport()
        with self.assertRaises(UserError):
            self._pay(invoice, transport, series=False)
        self.assertFalse(transport.posts("recibos"))
        self.assertFalse(
            self.env["account.payment"].search(
                [("partner_id", "=", self.consumer.id)], order="id desc", limit=1
            )
        )
        invoice.invalidate_recordset()
        self.assertEqual(invoice.payment_state, "not_paid")

    def test_receipt_cancel_voids_faturacerto_receipt(self):
        """Cancelling the payment annuls the remote receipt first."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = self._receipt_transport()
        payment = self._pay(invoice, transport)
        payment.invalidate_recordset()
        transport.calls.clear()
        with patch("requests.request", side_effect=transport):
            payment.action_cancel()
        payment.invalidate_recordset()
        self.assertEqual(payment.state, "canceled")
        anular = [
            call
            for call in transport.calls
            if call["url"].endswith("/api/v1/recibos/601/anular")
        ]
        self.assertTrue(anular)
        self.assertEqual(anular[0]["json"]["motivo"], "Anulado no Odoo")

    def test_receipt_failure_blocks_reconciliation(self):
        """A refused receipt rolls back the payment and its
        reconciliation — nothing is left half-issued."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = self._receipt_transport(
            post_recibo_status=422,
            post_recibo={
                "message": "serie nao comunicada",
                "errors": {"serie_id": ["nao comunicada"]},
            },
        )
        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({})
        )
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
        ):
            wizard.with_context(dont_redirect_to_payments=True).action_create_payments()
        self.assertFalse(
            self.env["account.payment"].search(
                [("partner_id", "=", self.consumer.id)], order="id desc", limit=1
            )
        )
        invoice.invalidate_recordset()
        self.assertEqual(invoice.payment_state, "not_paid")

    def test_cancel_reason_over_50_chars_is_rejected(self):
        """The API caps motivo at 50 chars; longer reasons fail locally."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = _FaturaCertoTransport()
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
        ):
            invoice.with_context(l10n_pt_doc_cancel_reason="x" * 51).button_cancel()
        self.assertFalse(
            [call for call in transport.calls if call["url"].endswith("/anular")]
        )
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")
