# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import os
import unittest
from unittest.mock import patch

import requests

from odoo import Command, fields
from odoo.tests import common

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.l10n_pt_account_faturacerto.models import (
    l10n_pt_fiscal_provider_faturacerto as provider_module,
)

BASE_URLS = provider_module.BASE_URLS


@common.tagged("faturacerto_live", "post_install", "-standard", "-at_install")
class TestFaturaCertoLive(AccountTestInvoicingCommon):
    """Opt-in live checks against the real FaturaCerto API.

    The non-standard ``faturacerto_live`` tag selects these checks
    without Odoo's outbound request catcher. The checks skip unless
    ``FATURACERTO_API_KEY`` is exported. The key is only configured
    inside the test transaction. ``FATURACERTO_ENVIRONMENT`` selects
    ``sandbox`` (default) or ``production``; series codes can be pinned
    with ``FATURACERTO_SERIE_FT``/``_NC`` and a white-label
    partner token maps its company with ``FATURACERTO_EMPRESA_ID``.
    """

    country_code = "PT"
    chart_template = "pt"

    @classmethod
    def setUpClass(cls):
        key = os.environ.get("FATURACERTO_API_KEY", "").strip()
        if not key:
            raise unittest.SkipTest("FATURACERTO_API_KEY is not set.")
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.change_company_country(cls.company, cls.env.ref("base.pt"))
        cls.environment = (
            os.environ.get("FATURACERTO_ENVIRONMENT", "sandbox").strip() or "sandbox"
        )
        if cls.environment not in BASE_URLS:
            raise unittest.SkipTest(
                "FATURACERTO_ENVIRONMENT must be 'sandbox' or 'production'."
            )
        cls.company.l10n_pt_faturacerto_api_key = key
        cls.company.l10n_pt_faturacerto_environment = cls.environment
        empresa_id = os.environ.get("FATURACERTO_EMPRESA_ID", "").strip()
        if empresa_id:
            if not empresa_id.isdigit() or int(empresa_id) <= 0:
                raise unittest.SkipTest(
                    "FATURACERTO_EMPRESA_ID must be a positive integer."
                )
            cls.company.l10n_pt_faturacerto_empresa_id = int(empresa_id)
        cls.faturacerto_record = cls.env["l10n_pt.fiscal.provider"]._register_provider(
            "faturacerto"
        )
        cls.provider = cls.faturacerto_record
        cls.consumer = cls.env["res.partner"].create({"name": "Final Consumer"})

    @staticmethod
    def _series_code(env_name):
        return os.environ.get(env_name, "").strip() or False

    def test_series_access(self):
        """The configured key can list communicated series."""
        series = self.provider._request(
            self.company,
            self.environment,
            "GET",
            "series",
            params={"tipo_documento": "FT", "ativa": "true"},
        )
        self.assertIsInstance(series, dict)
        self.assertIsInstance(series.get("data"), list)

    def test_training_invoice(self):
        """A synthetic invoice posts through FaturaCerto."""
        self.provider._sync_document_series()

        def series_record(env_name, doc_type):
            code = self._series_code(env_name)
            if not code:
                return False
            record = self.env["l10n_pt.fiscal.series"].search(
                [
                    ("provider_code", "=", "faturacerto"),
                    ("company_id", "=", self.company.id),
                    ("doc_type", "=", doc_type),
                    ("code", "=", code),
                ],
                limit=1,
            )
            if not record:
                self.fail(
                    f"FaturaCerto series {code} ({doc_type}) was not found after sync."
                )
            return record.id

        journal = self.env["account.journal"].create(
            {
                "name": "FaturaCerto Live Check",
                "type": "sale",
                "code": "FLIVE",
                "company_id": self.company.id,
            }
        )
        journal.write(
            {
                "l10n_pt_doc_provider_id": self.faturacerto_record.id,
                "l10n_pt_doc_series_invoice_id": series_record(
                    "FATURACERTO_SERIE_FT", "FT"
                ),
                "l10n_pt_doc_series_credit_note_id": series_record(
                    "FATURACERTO_SERIE_NC", "NC"
                ),
            }
        )
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.consumer.id,
                "journal_id": journal.id,
                "invoice_date": fields.Date.context_today(self),
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": self.product_a.id,
                            "name": "FaturaCerto live connectivity check",
                            "quantity": 1,
                            "price_unit": 1.0,
                            "tax_ids": [
                                Command.set([self.company_data["default_tax_sale"].id])
                            ],
                        }
                    )
                ],
            }
        )
        base = BASE_URLS[self.environment]
        real_request = requests.request

        def guarded_request(method, url, **kwargs):
            if not url.startswith(base):
                self.fail(f"Live check attempted a non-FaturaCerto request: {url}")
            return real_request(method, url, **kwargs)

        with patch("requests.request", side_effect=guarded_request):
            invoice.action_post()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")
        self.assertTrue(
            str(invoice.l10n_pt_doc_id or "").isascii()
            and str(invoice.l10n_pt_doc_id).isdigit()
            and int(invoice.l10n_pt_doc_id) > 0,
            "The posted invoice has no valid FaturaCerto document id.",
        )
        self.assertTrue(
            (invoice.l10n_pt_doc_number or "").startswith("FT "),
            "The posted invoice has no FaturaCerto FT number.",
        )
        fiscal_document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search([("related_ref", "=", f"{invoice._name},{invoice.id}")])
        )
        self.assertEqual(fiscal_document.environment, self.environment)
