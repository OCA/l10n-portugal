# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from contextlib import ExitStack, contextmanager
from unittest.mock import Mock, patch

from odoo.exceptions import UserError
from odoo.tests import common, tagged

PROVIDER_CODE = "fake"
FAKE_SELECTION = {PROVIDER_CODE: "Fake Provider"}


@tagged("post_install", "-at_install")
class TestStockFiscalProvider(common.TransactionCase):
    """Operation types hold the fiscal configuration (provider, document
    type, series pin) that pickings snapshot — the stock counterpart of
    the account journal rules."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fiscal_documents = cls.env["l10n_pt.fiscal.document"].sudo()
        provider_model = cls.env["l10n_pt.fiscal.provider"].__class__
        with patch.dict(provider_model._fields["code"]._selection, FAKE_SELECTION):
            cls.provider = cls.env["l10n_pt.fiscal.provider"].create(
                {"code": PROVIDER_CODE, "name": "Fake Provider"}
            )
        cls.company = cls.env.company
        cls.company.account_fiscal_country_id = cls.env.ref("base.pt")
        cls.picking_type = cls.env["stock.picking.type"].search(
            [("code", "=", "incoming"), ("company_id", "=", cls.company.id)],
            limit=1,
        )
        if not cls.picking_type:
            raise common.SkipTest("No incoming operation type available")

    @contextmanager
    def _provider_patch(self, stub=None):
        """Resolve ``fake`` to ``stub`` and yield the provider record."""
        provider_model = self.env["l10n_pt.fiscal.provider"].__class__
        stub = stub or Mock()
        stub._is_available.return_value = True
        stub._get_document_type.return_value = "GT"
        stub._supports_document_series.return_value = False
        stub._get_fiscal_document_pdf.return_value = None
        contract_methods = (
            "_is_available",
            "_get_document_type",
            "_create_fiscal_document",
            "_cancel_fiscal_document",
            "_get_fiscal_document_pdf",
            "_supports_document_series",
            "_sync_document_series",
        )
        patches = [
            patch.object(
                provider_model, "_provider_codes", return_value=[PROVIDER_CODE]
            ),
            # Selection fields validate writes against ``_selection``;
            # registering a fake code needs it whitelisted for the test.
            patch.dict(provider_model._fields["code"]._selection, FAKE_SELECTION),
        ]
        patches += [
            patch.object(
                provider_model,
                method,
                lambda self_, *args, _method=method, **kwargs: getattr(stub, _method)(
                    *args, **kwargs
                ),
            )
            for method in contract_methods
        ]
        with ExitStack() as stack:
            for patcher in patches:
                stack.enter_context(patcher)
            yield self.provider, stub

    def _configure_type(self, doc_type="GT", series=None):
        vals = {
            "l10n_pt_doc_provider_id": self.provider.id,
            "l10n_pt_doc_type": doc_type,
        }
        if series:
            vals["l10n_pt_doc_series_id"] = series.id
        self.picking_type.write(vals)

    def _series(self, doc_type, remote_code=None):
        return self.env["l10n_pt.fiscal.series"].create(
            {
                "provider_id": self.provider.id,
                "company_id": self.company.id,
                "remote_code": remote_code or f"{doc_type}-remote",
                "code": f"{doc_type}2026A",
                "doc_type": doc_type,
                "name": f"{doc_type} series",
            }
        )

    def _picking(self):
        product = self.env["product.product"].create(
            {"name": "Fiscal Test Product", "is_storable": True}
        )
        picking_type = self.picking_type
        src_location = picking_type.default_location_src_id.id
        dest_location = picking_type.default_location_dest_id.id
        return self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "partner_id": self.env["res.partner"]
                .create({"name": "Fiscal Test Partner"})
                .id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": product.id,
                            "product_uom_qty": 1,
                            "location_id": src_location,
                            "location_dest_id": dest_location,
                        },
                    )
                ],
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

    def test_operation_type_requires_doc_type_with_provider(self):
        """A provider without a document type is ambiguous; a document
        type without a provider does nothing — both are rejected."""
        with self.assertRaises(UserError):
            self.picking_type.l10n_pt_doc_provider_id = self.provider
        with self.assertRaises(UserError):
            self.picking_type.l10n_pt_doc_type = "GT"

    def test_clearing_provider_clears_type_and_series(self):
        """The form hides the document type and series once the provider
        is cleared but keeps their values; saving must clear them too,
        or the pairing constraint would reject the write."""
        series = self._series("GT")
        self._configure_type(series=series)
        self.picking_type.write(
            {
                "l10n_pt_doc_provider_id": False,
                "l10n_pt_doc_type": "GT",
                "l10n_pt_doc_series_id": series.id,
            }
        )
        self.assertFalse(self.picking_type.l10n_pt_doc_provider_id)
        self.assertFalse(self.picking_type.l10n_pt_doc_type)
        self.assertFalse(self.picking_type.l10n_pt_doc_series_id)

    def test_operation_type_series_pin_serves_own_doc_type(self):
        """The pinned series only resolves for the document type the
        operation type issues."""
        gt_series = self._series("GT")
        self._series("GR", remote_code="GR-remote")
        self._configure_type(doc_type="GT", series=gt_series)
        self.assertEqual(self.picking_type._l10n_pt_doc_series("GT"), gt_series)
        self.assertFalse(self.picking_type._l10n_pt_doc_series("GR"))
        self.assertFalse(self.picking_type._l10n_pt_doc_series("FT"))

    def test_operation_type_provider_requires_pt_company(self):
        """Providers only apply to Portuguese companies."""
        provider_model = self.env["l10n_pt.fiscal.provider"].__class__
        with patch.dict(
            provider_model._fields["code"]._selection,
            FAKE_SELECTION | {"fake2": "Fake Provider 2"},
        ):
            other_provider = self.env["l10n_pt.fiscal.provider"].create(
                {"code": "fake2", "name": "Fake Provider 2"}
            )
        self._configure_type()
        fiscal_country = self.company.account_fiscal_country_id
        self.company.account_fiscal_country_id = self.env.ref("base.us")
        try:
            with self.assertRaises(UserError):
                self.picking_type.write({"l10n_pt_doc_provider_id": other_provider.id})
        finally:
            self.company.account_fiscal_country_id = fiscal_country

    def test_picking_snapshots_operation_type_provider(self):
        """A new picking copies the provider configured on its
        operation type."""
        with self._provider_patch():
            self._configure_type()
            picking = self._picking()
        self.assertEqual(picking.l10n_pt_doc_provider_id, self.provider)

    def test_picking_series_pin_resolves_from_operation_type(self):
        """The operation type's series pin resolves through the picking's
        fiscal series source."""
        gt_series = self._series("GT")
        self._configure_type(doc_type="GT", series=gt_series)
        picking = self._picking()
        self.assertEqual(picking._l10n_pt_doc_series_for("GT"), gt_series)

    def test_series_sync_covers_operation_types(self):
        """Series sync gathers providers from journals and operation
        types alike."""
        with self._provider_patch():
            self._configure_type()
            providers = self.env[
                "l10n_pt.fiscal.series"
            ]._l10n_pt_series_sync_providers()
        self.assertIn(self.provider, providers)

    def test_picking_with_fiscal_document_cannot_be_deleted(self):
        """A picking linked to a fiscal document stays undeletable —
        the registry is an audit trail."""
        picking = self._picking()
        self.fiscal_documents._register_document(
            {
                "provider": PROVIDER_CODE,
                "company_id": self.company.id,
                "doc_type": "GT",
                "document_kind": "transport",
                "remote_id": f"gt-{picking.id}",
                "currency_id": self.company.currency_id.id,
            },
            source=picking,
        )
        with self.assertRaises(UserError):
            picking.unlink()

    def test_validate_issues_transport_document(self):
        """Validating a picking on a provider-enabled operation type
        issues the legal document and stores its identity."""
        stub = Mock()

        def fake_create(document):
            document._l10n_pt_store_document("remote-gt-1", "GT 2026A/1")

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            picking.invalidate_recordset()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.l10n_pt_doc_id, "remote-gt-1")
        self.assertEqual(picking.l10n_pt_doc_number, "GT 2026A/1")
        self.assertTrue(
            picking.message_ids.filtered(
                lambda message: "GT 2026A/1" in (message.body or "")
            )
        )

    def test_validate_issues_when_type_configured_after_confirm(self):
        """A picking created and confirmed before the operation type
        was configured still picks up the fiscal setup and issues on
        validation."""
        stub = Mock()

        def fake_create(document):
            document._l10n_pt_store_document("remote-gt-2", "GT 2026A/2")

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            picking = self._picking()
            picking.action_confirm()
            self._configure_type()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.l10n_pt_doc_provider_id, self.provider)
        self.assertEqual(picking.l10n_pt_doc_id, "remote-gt-2")
