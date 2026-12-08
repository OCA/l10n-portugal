# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import common, tagged


@tagged("post_install", "-at_install")
class TestFiscalDocument(common.TransactionCase):
    """The registry is the only write path for fiscal documents."""

    def setUp(self):
        super().setUp()
        self.company = self.env.company
        self.registry = self.env["l10n_pt.fiscal.document"].sudo()

    def _vals(self, **overrides):
        return {
            "provider": "fake",
            "company_id": self.company.id,
            "doc_type": "FT",
            "document_kind": "invoice",
            "remote_id": "42",
            "currency_id": self.company.currency_id.id,
        } | overrides

    def test_register_document_creates_row(self):
        document = self.registry._register_document(self._vals())
        self.assertTrue(document.id)
        self.assertEqual(document.remote_id, "42")
        self.assertEqual(document.document_kind, "invoice")

    def test_register_document_is_idempotent(self):
        """A provider replay returns the stored row unchanged."""
        first = self.registry._register_document(self._vals())
        second = self.registry._register_document(
            self._vals(state="done", name="FT 1/1")
        )
        self.assertEqual(first, second)
        self.assertEqual(
            self.registry.search_count(
                [
                    ("provider", "=", "fake"),
                    ("doc_type", "=", "FT"),
                    ("remote_id", "=", "42"),
                ]
            ),
            1,
        )

    def test_register_document_requires_keys(self):
        with self.assertRaises(ValidationError):
            self.registry._register_document(self._vals(remote_id=False))

    def test_document_kind_is_required(self):
        with self.assertRaises(ValidationError):
            self.registry._register_document(self._vals(document_kind=False))

    def test_related_ref_comes_from_source(self):
        move = self.env["account.move"].search([], limit=1)
        if not move:
            self.skipTest("No account.move available")
        document = self.registry._register_document(
            self._vals(related_ref="account.payment,1"), source=move
        )
        self.assertEqual(document.related_ref, move)

    def test_related_ref_resolves_from_provider_identity(self):
        move = self.env["account.move"].search([], limit=1)
        if not move or "l10n_pt_doc_id" not in move._fields:
            self.skipTest("No provider-linked account.move available")
        provider_model = self.env["l10n_pt.fiscal.provider"].__class__
        # Selection fields validate writes against ``_selection``;
        # registering a fake code needs it whitelisted for the test.
        with patch.dict(
            provider_model._fields["code"]._selection, {"fake": "Fake Provider"}
        ):
            provider = self.env["l10n_pt.fiscal.provider"].create(
                {"name": "Fake Provider", "code": "fake"}
            )
        move.sudo().write(
            {
                "l10n_pt_doc_provider_id": provider.id,
                "l10n_pt_doc_id": "remote-42",
            }
        )
        document = self.registry._register_document(
            self._vals(remote_id="remote-42", company_id=move.company_id.id)
        )
        self.assertEqual(document.related_ref, move)
