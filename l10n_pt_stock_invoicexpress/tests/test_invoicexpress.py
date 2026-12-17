import json
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import Form, common

from odoo.addons.l10n_pt_account_invoicexpress.tests.invoicexpress_mock import (
    mock_request_side_effect,
)
from odoo.addons.l10n_pt_account_invoicexpress.tests.test_invoicexpress import (
    TestInvoiceXpress,
)


@common.tagged("-at_install", "post_install")
class TestInvoiceXpressStock(TestInvoiceXpress):
    def setUp(self):
        super().setUp()
        self.StockPicking = self.env["stock.picking"]
        self.provider = self.env["l10n_pt.fiscal.provider"]._get_provider(
            "invoicexpress"
        )
        self.assertTrue(self.provider, "InvoiceXpress provider not registered")
        stock_location = self.env.ref("stock.stock_location_stock")
        self.warehouse = self.env["stock.warehouse"].search(
            [
                ("lot_stock_id", "=", stock_location.id),
                ("company_id", "=", self.company.id),
            ],
            limit=1,
        )
        if not self.warehouse:
            # Create a warehouse for the test company if none exists
            self.warehouse = self.env["stock.warehouse"].create(
                {
                    "name": "Test Warehouse",
                    "company_id": self.company.id,
                    "lot_stock_id": stock_location.id,
                }
            )
        # Transport documents require a complete address on both ends;
        # the shared customer fixture only carries city/ZIP/country.
        self.partnerA.street = "Rua do Ouro, 1"
        self.warehouse.partner_id.write(
            {
                "street": "Rua da Fábrica, 10",
                "city": "Porto",
                "zip": "4000-001",
                "country_id": self.pt_country.id,
            }
        )
        # Setup defaults for Operation Types
        self.warehouse.company_id._update_default_doctype()
        self.warehouse.out_type_id.write(
            {
                "l10n_pt_doc_provider_id": self.provider.id,
                "l10n_pt_doc_type": "GT",
            }
        )

    @patch("requests.request")
    def test_102_create_invoicexpress_picking(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        # Create a new picking with one product
        picking_form = Form(self.StockPicking)
        picking_form.partner_id = self.partnerA
        picking_form.picking_type_id = self.warehouse.out_type_id
        scheduled_date = fields.Datetime.now() + timedelta(days=1)
        picking_form.scheduled_date = scheduled_date
        picking_form.origin = "Picking-Test"
        with picking_form.move_ids.new() as move_line:
            move_line.product_id = self.productA
            move_line.product_uom_qty = 2
        self.delivery_order = picking_form.save()
        self.assertTrue(self.delivery_order.scheduled_date)

        self.assertEqual(
            self.delivery_order.partner_id.country_id,
            self.pt_country,
            "Country is Portugal",
        )

        self.delivery_order.action_confirm()
        self.delivery_order.action_assign()
        self.delivery_order.move_line_ids.filtered(
            lambda ml: ml.product_id == self.productA
        ).quantity = 2.0
        self.assertEqual(
            self.delivery_order.state, "assigned", "Delivery Order assigned"
        )

        self.delivery_order.button_validate()
        self.assertTrue(self.delivery_order.l10n_pt_doc_id)
        self.assertTrue(self.delivery_order.l10n_pt_doc_number.startswith("GT "))
        self.assertEqual(
            self.delivery_order.l10n_pt_doc_type, "GT", "AT transport type"
        )

    def _create_exempt_product(self, name="Exempt Product", reason="M01"):
        tax_group = self.env["account.tax.group"].search(
            [("name", "=", "IVA0 group")], limit=1
        )
        if not tax_group:
            tax_group = self.env["account.tax.group"].create(
                {
                    "name": "IVA0 group",
                    "country_id": self.pt_country.id,
                    "l10n_pt_tax_region": "PT",
                }
            )
        tax = self.AccountTax.with_context(chart_template_load=reason is False).create(
            {
                "name": f"IVA0 {reason or 'Without reason'}",
                "type_tax_use": "sale",
                "amount_type": "percent",
                "amount": 0.0,
                "l10n_pt_tax_exemption_reason": reason,
                "country_id": self.pt_country.id,
                "tax_group_id": tax_group.id,
            }
        )
        tax.invoicexpress_id = "12345"
        product = self.ProductProduct.create(
            {
                "name": name,
                "list_price": "10.0",
                "is_storable": True,
                "invoice_policy": "order",
            }
        )
        product.write({"taxes_id": [(6, 0, [tax.id])]})
        return product, tax

    def _sale_journal(self):
        journal = self.sale_journals.filtered(lambda j: j.company_id == self.company)[
            :1
        ]
        self.assertTrue(journal, "No sales journal for the test company")
        return journal

    def _create_sale_order(self, product, tax):
        return self.env["sale.order"].create(
            {
                "partner_id": self.partnerA.id,
                "journal_id": self._sale_journal().id,
                "order_line": [
                    (
                        0,
                        0,
                        {
                            "product_id": product.id,
                            "product_uom_id": product.uom_id.id,
                            "product_uom_qty": 1,
                            "price_unit": 10.0,
                            "tax_ids": [(6, 0, [tax.id])],
                        },
                    )
                ],
            }
        )

    def _create_picking(self, product, quantity=1, extra_product=None):
        """Create and prepare a picking with the given product."""
        products = (product, extra_product) if extra_product else (product,)
        for item in products:
            self.env["stock.quant"]._update_available_quantity(
                item, self.warehouse.lot_stock_id, quantity
            )
        picking_form = Form(self.StockPicking)
        picking_form.partner_id = self.partnerA
        picking_form.picking_type_id = self.warehouse.out_type_id
        picking_form.scheduled_date = fields.Datetime.now() + timedelta(days=1)
        for item in products:
            with picking_form.move_ids.new() as move:
                move.product_id = item
                move.product_uom_qty = quantity
        picking = picking_form.save()
        picking.action_confirm()
        picking.action_assign()
        picking.move_line_ids.filtered(
            lambda ml: ml.product_id in products
        ).quantity = float(quantity)
        return picking

    @patch("requests.request")
    def test_110_transport_uses_tax_exemption_reason(self, mock_request):
        """A standalone transport guide sends the reason configured on its tax."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product(reason="M07")
        picking = self._create_picking(product)

        picking.button_validate()

        self.assertEqual(self._transport_payload(mock_request)["tax_exemption"], "M07")

    @patch("requests.request")
    def test_120_transport_rejects_conflicting_exemption_reasons(self, mock_request):
        """Items with different exemption codes must ship on separate guides."""
        mock_request.side_effect = mock_request_side_effect
        first, _tax = self._create_exempt_product(reason="M01")
        second, _tax = self._create_exempt_product(reason="M07")
        picking = self._create_picking(first, extra_product=second)

        with self.assertRaisesRegex(UserError, "Split this transport document"):
            picking.button_validate()
        mock_request.assert_not_called()

    @patch("requests.request")
    def test_130_delivery_uses_sale_line_tax(self, mock_request):
        """A delivery uses the tax chosen on the sale line, not the product tax."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product(reason="M01")
        _other_product, sale_tax = self._create_exempt_product(reason="M07")
        self.env["stock.quant"]._update_available_quantity(
            product, self.warehouse.lot_stock_id, 1
        )
        sale_order = self._create_sale_order(product, sale_tax)
        sale_order.action_confirm()
        self.assertEqual(len(sale_order.picking_ids), 1, "A delivery should be created")
        delivery = sale_order.picking_ids
        delivery.action_assign()
        delivery.move_line_ids.quantity = 1.0

        delivery.button_validate()

        self.assertEqual(self._transport_payload(mock_request)["tax_exemption"], "M07")

    @patch("requests.request")
    def test_140_delivery_tax_exemption_missing_raises(self, mock_request):
        """A zero-rate chart tax without an exemption code blocks the guide."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product(reason=False)
        picking = self._create_picking(product)

        with self.assertRaisesRegex(UserError, "Set a VAT exemption reason"):
            picking.button_validate()
        mock_request.assert_not_called()

    def test_150_invoice_keeps_sale_line_tax_exemption(self):
        """An invoice from a sale uses the exemption configured on its line tax."""
        product, tax = self._create_exempt_product(reason="M07")
        sale_order = self._create_sale_order(product, tax)
        sale_order.action_confirm()

        self.env["sale.advance.payment.inv"].with_context(
            active_ids=sale_order.ids
        ).create({}).create_invoices()

        invoice = sale_order.invoice_ids
        self.assertEqual(len(invoice), 1)
        self.assertEqual(invoice.invoicexpress_tax_exemption, "M07")

    @patch("requests.request")
    def test_160_cancel_fiscal_document_row_voids_only_that_document(
        self, mock_request
    ):
        """Anular on a fiscal document registry row voids that transport
        document on InvoiceXpress; sibling documents of the same picking
        stay issued."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product()
        picking = self._create_picking(product)
        picking.button_validate()
        document = self.env["l10n_pt.fiscal.document"].search(
            [("related_ref", "=", f"stock.picking,{picking.id}")], limit=1
        )
        self.assertEqual(document.state, "done")
        # A second issued document on the same picking (e.g. a reissued
        # guide) must survive the row-level annulment.
        sibling = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            ._register_document(
                {
                    "provider": "invoicexpress",
                    "company_id": self.company.id,
                    "doc_type": "GT",
                    "document_kind": "transport",
                    "remote_id": "99999999",
                    "currency_id": self.company.currency_id.id,
                },
                source=picking,
            )
        )

        mock_request.reset_mock()
        document.cancel_reason = "Emitida por engano"
        document.action_l10n_pt_cancel_document()

        void_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "change-state.json" in call.args[1]
        ]
        self.assertEqual(len(void_calls), 1)
        self.assertIn(
            f"/transports/{document.remote_id}/change-state.json",
            void_calls[0].args[1],
        )
        # Guide documents cancel with state "canceled" plus a mandatory
        # reason — "annulled" is rejected by the API (CantHandle).
        payload = json.loads(void_calls[0].kwargs["data"])["transport"]
        self.assertEqual(payload["state"], "canceled")
        self.assertEqual(payload["message"], "Emitida por engano")
        document.invalidate_recordset()
        sibling.invalidate_recordset()
        self.assertEqual(document.state, "cancel")
        self.assertEqual(sibling.state, "done")

    @patch("requests.request")
    def test_170_transport_items_include_entire_package_contents(self, mock_request):
        """A customer shipping a full package expects its contents on the guide."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product()
        package = self.env["stock.package"].create({"name": "PACK-1"})
        self.env["stock.quant"]._update_available_quantity(
            product, self.warehouse.lot_stock_id, 2, package_id=package
        )
        picking_form = Form(self.StockPicking)
        picking_form.partner_id = self.partnerA
        picking_form.picking_type_id = self.warehouse.out_type_id
        picking_form.scheduled_date = fields.Datetime.now() + timedelta(days=1)
        picking = picking_form.save()
        picking.action_add_entire_packs(package.id)
        picking.action_confirm()
        picking.action_assign()

        picking.button_validate()

        items = self._transport_payload(mock_request)["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["quantity"], 2.0)
        self.assertIn("(PACK-1)", items[0]["description"])

    def _transport_payload(self, mock_request):
        call = next(
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and call.args[1].endswith("/transports.json")
        )
        return json.loads(call.kwargs["data"])["transport"]
