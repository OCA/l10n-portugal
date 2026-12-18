# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from unittest.mock import Mock, patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools.safe_eval import safe_eval


@tagged("post_install", "-at_install")
class TestSaleFiscalProvider(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        portugal = cls.env.ref("base.pt")
        cls.company.write(
            {"country_id": portugal.id, "account_fiscal_country_id": portugal.id}
        )
        cls.partner = cls.env["res.partner"].create(
            {"name": "Fiscal Sale Customer", "country_id": portugal.id}
        )
        cls.product = cls.env["product.product"].create(
            {"name": "Fiscal Service", "type": "service", "list_price": 100}
        )
        cls.documents = cls.env["l10n_pt.fiscal.document"]

    def setUp(self):
        super().setUp()
        providers = self.env["l10n_pt.fiscal.provider"]
        code_field = providers._fields["code"]
        fake = ("fake_sale", "Fake Sale Provider")
        self.enterContext(patch.dict(code_field._selection, [fake]))
        self.enterContext(
            patch.object(code_field, "selection", (*code_field.selection, fake))
        )
        self.provider = providers.create({"code": fake[0], "name": fake[1]})
        self.company.l10n_pt_sale_provider_id = self.provider
        self.issue = Mock(side_effect=self._issued_values)
        self.void = Mock(return_value=None)
        self.pdf = Mock(return_value=None)
        self.payload = Mock(side_effect=self._payload)
        self.enterContext(
            patch.multiple(
                type(providers),
                _get_sale_document_types=Mock(return_value=("OR", "PF", "NE")),
                _is_available=Mock(return_value=True),
                _issue_sale_fiscal_document=self.issue,
                _void_sale_fiscal_document=self.void,
                _get_fiscal_document_pdf=self.pdf,
                _get_sale_payload=self.payload,
            )
        )

    def test_print_requires_an_issued_or_and_then_reuses_it(self):
        """Printing blocks until the OR is issued; reprinting reuses it."""
        order = self._order()
        self.assertFalse(order.l10n_pt_primary_current)
        with self.assertRaisesRegex(UserError, "Issue the fiscal document"):
            self._print(order)
        self.issue.assert_not_called()

        order.action_l10n_pt_issue_document()

        document = self._history(order)
        self.assertEqual(order.state, "draft")
        self.assertTrue(order.l10n_pt_primary_current)
        self.assertEqual(document.related_ref, order)
        self.assertEqual(document.company_id, order.company_id)
        self.assertEqual(document.provider, self.provider.code)
        self.assertEqual(document.doc_type, "OR")
        self.assertEqual(document.document_kind, "commercial")
        self.assertEqual(document.state, "done")
        self.assertEqual(document.remote_id, "1")
        self.assertEqual(document.name, "OR TEST/1")
        self.assertEqual(document.date, fields.Date.today())
        self.assertEqual(document.atcud, "TESTATCUD-1")
        self.assertEqual(document.referencia_externa, f"{order.name}-OR")
        self.assertEqual(document.currency_id, order.currency_id)
        self.assertEqual(document.amount_total, order.amount_total)
        self.assertTrue(document.payload_hash)

        self._print(order)
        self.issue.assert_called_once()
        self.assertEqual(self._history(order), document)

    def test_confirmed_order_issues_ne_and_the_proforma_action_issues_pf(self):
        """A confirmed order stages an NE; the pro-forma action issues a PF."""
        order = self._order()
        order.action_confirm()
        self.assertFalse(self._history(order))
        self.assertFalse(order.l10n_pt_primary_current)
        with self.assertRaisesRegex(UserError, "Issue the fiscal document"):
            self._print(order)

        order.action_l10n_pt_issue_document()
        order.action_l10n_pt_issue_proforma()

        self.assertEqual(order.state, "sale")
        self.assertEqual(self.issue.call_count, 2)
        self.assertCountEqual(self._history(order).mapped("doc_type"), ["NE", "PF"])
        self.assertTrue(order.l10n_pt_primary_current)
        self._print(order)
        self.assertEqual(self.issue.call_count, 2)

    def test_issue_button_publishes_a_new_version(self):
        """The fiscal button always issues a new document number."""
        order = self._order()
        order.action_l10n_pt_issue_document()
        first = self._history(order)

        order.action_l10n_pt_issue_document()
        order.action_l10n_pt_issue_document()

        documents = self._history(order)
        self.assertEqual(len(documents), 3)
        self.assertEqual(documents.mapped("doc_type"), ["OR", "OR", "OR"])
        self.assertEqual(documents.mapped("state"), ["done"] * 3)
        self.assertEqual(len(set(documents.mapped("remote_id"))), 3)
        self.assertNotIn(first, documents - first)

    def test_changed_payload_blocks_printing_until_reissued(self):
        """Editing the order after issuance blocks printing until reissued."""
        order = self._order()
        order.action_l10n_pt_issue_document()
        first = self._history(order)

        line = order.order_line.filtered(lambda l: not l.display_type)[:1]
        line.price_unit = 150
        self.assertFalse(order.l10n_pt_primary_current)
        with self.assertRaisesRegex(UserError, "Issue the fiscal document"):
            self._print(order)
        self.issue.assert_called_once()

        order.action_l10n_pt_issue_document()

        documents = self._history(order)
        self.assertEqual(len(documents), 2)
        self.assertNotEqual(documents[0].payload_hash, documents[1].payload_hash)
        self.assertIn(first, documents)
        self.assertTrue(order.l10n_pt_primary_current)
        self._print(order)

    def test_proforma_send_requires_a_current_issued_proforma(self):
        """Sending a proforma needs an issued one; editing the order revokes it."""
        order = self._order()
        self.assertTrue(order.l10n_pt_can_issue_proforma)
        self.assertFalse(order.l10n_pt_proforma_current)
        with self.assertRaisesRegex(UserError, "pro-forma"):
            self._print(order, "sale.action_report_pro_forma_invoice")

        order.action_l10n_pt_issue_proforma()

        self.assertEqual(self._history(order).doc_type, "PF")
        self.assertTrue(order.l10n_pt_proforma_current)

        line = order.order_line.filtered(lambda l: not l.display_type)[:1]
        order.write({"order_line": [Command.update(line.id, {"price_unit": 150})]})
        self.assertFalse(order.l10n_pt_proforma_current)

        order.action_l10n_pt_issue_proforma()
        self.assertTrue(order.l10n_pt_proforma_current)
        self.assertEqual(len(self._history(order)), 2)

    def test_on_print_policy_issues_at_print_time(self):
        """On Print mode: printing never blocks; the first print issues
        the document best-effort and later prints reuse it."""
        self.provider.quotation_policy = "on_print"
        order = self._order()

        self._print(order)

        self.issue.assert_called_once()
        document = self._history(order)
        self.assertEqual(len(document), 1)
        self.assertEqual(document.doc_type, "OR")

        self._print(order)
        self.issue.assert_called_once()

    def test_on_print_failure_still_prints(self):
        """On Print mode: a failed issuance never blocks the printout,
        which falls back to the uncertified render."""
        self.provider.quotation_policy = "on_print"
        self.issue.side_effect = UserError("provider down")
        order = self._order()

        self._print(order)

        self.assertFalse(self._history(order))

    def test_on_print_send_also_issues(self):
        """On Print mode: sending the quotation is not blocked and the
        report render behind it issues the document."""
        self.provider.quotation_policy = "on_print"
        order = self._order()

        self._print(order)

        self.issue.assert_called_once()
        error = order._l10n_pt_required_document_error("sale.action_report_saleorder")
        self.assertFalse(error)

    def test_annulment_requires_reason_and_remote_success(self):
        """Only the selected document is annulled, and the same type may be reissued."""
        order = self._order()
        order.action_l10n_pt_issue_document()
        quotation = self._history(order)
        order.action_l10n_pt_issue_proforma()
        proforma = self._history(order) - quotation

        blank_reason_wizard = self._cancel_wizard(quotation, "   ")
        with self.assertRaises(UserError):
            blank_reason_wizard.action_confirm()
        self.void.assert_not_called()
        self.assertEqual(quotation.state, "done")

        wizard = self._cancel_wizard(quotation, "Customer corrected the quotation")

        def refuse_annulment(order, document, reason):
            self.assertEqual(document.state, "done")
            raise UserError(self.env._("Provider refused annulment"))

        self.void.side_effect = refuse_annulment
        with self.assertRaisesRegex(UserError, "Provider refused annulment"):
            wizard.action_confirm()
        self.assertEqual(quotation.state, "done")
        self.assertEqual(order.state, "draft")

        self.void.side_effect = None
        self.void.reset_mock()
        wizard.action_confirm()
        self.void.assert_called_once_with(order, quotation, wizard.reason)
        self.assertEqual(quotation.state, "cancel")
        self.assertEqual(proforma.state, "done")
        self.assertEqual(order.state, "draft")

        order.action_l10n_pt_issue_document()
        history = self._history(order)
        replacement = history - quotation - proforma
        self.assertEqual(replacement.doc_type, "OR")
        self.assertEqual(replacement.state, "done")
        self.assertNotEqual(replacement.remote_id, quotation.remote_id)

    def test_sale_cancellation_requires_prior_annulment(self):
        """The salesperson annuls the live OR before using normal Sales cancellation."""
        order = self._order()
        order.action_l10n_pt_issue_document()
        document = self._history(order)
        self.issue.reset_mock()
        self.pdf.reset_mock()

        with self.assertRaises(UserError):
            order.action_cancel()
        self.assertEqual(order.state, "draft")
        self.assertEqual(document.state, "done")
        self.issue.assert_not_called()
        self.void.assert_not_called()
        self.pdf.assert_not_called()

        reason = "Customer withdrew the quotation"
        self._cancel_wizard(document, reason).action_confirm()
        self.assertEqual(document.state, "cancel")
        self.assertEqual(order.state, "draft")
        self.pdf.reset_mock()

        order.action_cancel()
        self.assertEqual(order.state, "cancel")
        self.assertEqual(document.state, "cancel")
        self.issue.assert_not_called()
        self.void.assert_called_once_with(order, document, reason)
        self.pdf.assert_not_called()

    def test_annulled_history_still_prevents_deletion(self):
        """An otherwise deletable quotation remains protected after annulment."""
        disposable = self._order()
        disposable.unlink()

        order = self._order()
        order.action_l10n_pt_issue_document()
        document = self._history(order)
        self._cancel_wizard(document, "No longer needed").action_confirm()
        self.assertEqual(document.state, "cancel")

        with self.assertRaises(UserError):
            order.unlink()
        self.assertEqual(self._history(order), document)

    def test_other_salesperson_cannot_read_issue_or_annul(self):
        """A salesperson cannot see or change another salesperson's fiscal rows."""
        other = new_test_user(
            self.env,
            login="other_fiscal_salesperson",
            groups="sales_team.group_sale_salesman",
            company_id=self.company.id,
            company_ids=[Command.set(self.company.ids)],
        )
        order = self._order()
        with self.assertRaises(AccessError):
            order.with_user(other).action_l10n_pt_issue_document()
        self.issue.assert_not_called()

        order.action_l10n_pt_issue_document()
        document = self._history(order)
        self.assertFalse(
            self.documents.with_user(other).search([("id", "=", document.id)])
        )
        with self.assertRaises(AccessError):
            self._cancel_wizard(
                document.with_user(other), "Not my quotation"
            ).action_confirm()
        self.void.assert_not_called()
        self.assertEqual(document.state, "done")

    def test_issuance_posts_a_chatter_note_with_the_pdf(self):
        """Issuing notes the document on the order chatter with the PDF."""
        self.pdf.return_value = b"%PDF-fake-test"
        order = self._order()

        order.action_l10n_pt_issue_document()

        document = self._history(order)
        self.assertTrue(document.pdf_attachment_id)
        note = order.message_ids.filtered(lambda m: document.name in (m.body or ""))[:1]
        self.assertTrue(note)
        self.assertEqual(note.subtype_id, self.env.ref("mail.mt_note"))
        self.assertIn(document.pdf_attachment_id, note.attachment_ids)

    def _order(self):
        return self.env["sale.order"].create(
            {
                "company_id": self.company.id,
                "partner_id": self.partner.id,
                "user_id": self.env.user.id,
                "order_line": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 2,
                            "price_unit": 100,
                        }
                    )
                ],
            }
        )

    def _print(self, order, report_xmlid="sale.action_report_saleorder"):
        """Render the sale report the way the Print menu does."""
        report = self.env.ref(report_xmlid)
        report._render_qweb_pdf(report.report_name, order.ids)

    def _history(self, order):
        action = order.action_view_l10n_pt_fiscal_documents()
        self.assertEqual(action["res_model"], self.documents._name)
        if action.get("res_id"):
            return self.documents.browse(action["res_id"])
        domain = action.get("domain", [])
        return self.documents.search(
            safe_eval(domain) if isinstance(domain, str) else domain
        )

    def _cancel_wizard(self, document, reason):
        return document.env["l10n_pt.sale.fiscal.cancel"].create(
            {"fiscal_document_id": document.id, "reason": reason}
        )

    def _payload(self, order, doc_type):
        return {
            "doc_type": doc_type,
            "lines": [
                (
                    line.product_id.id,
                    line.product_uom_qty,
                    line.price_unit,
                    line.discount,
                )
                for line in order.order_line
            ],
        }

    def _issued_values(self, order, doc_type):
        number = self.issue.call_count
        return {
            "remote_id": str(number),
            "name": f"{doc_type} TEST/{number}",
            "date": fields.Date.today(),
            "atcud": f"TESTATCUD-{number}",
            "preview_url": "https://example.invalid/fiscal/test",
            "referencia_externa": f"{order.name}-{doc_type}",
        }
