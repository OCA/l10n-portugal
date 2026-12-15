# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import logging
from urllib.parse import urlsplit

from odoo import api, exceptions, fields, models
from odoo.tools import SQL

_logger = logging.getLogger(__name__)

_ISSUE_STATES = {
    "OR": ("draft", "sent"),
    "PF": ("draft", "sent", "sale"),
    "NE": ("sale",),
}


class SaleOrder(models.Model):
    _inherit = "sale.order"

    l10n_pt_sale_provider_id = fields.Many2one(
        related="company_id.l10n_pt_sale_provider_id",
        string="Provider for New Documents",
        readonly=True,
    )
    l10n_pt_doc_type = fields.Selection(
        [
            ("OR", "Quotation (OR)"),
            ("PF", "Proforma Invoice (PF)"),
            ("NE", "Order Note (NE)"),
        ],
        string="Document Type",
        copy=False,
    )
    l10n_pt_sale_document_ids = fields.One2many(
        "l10n_pt.fiscal.document",
        "l10n_pt_sale_order_id",
        string="Fiscal Documents",
        readonly=True,
        copy=False,
        groups="sales_team.group_sale_salesman",
    )
    l10n_pt_fiscal_document_count = fields.Integer(
        compute="_compute_l10n_pt_sale_history_info",
        groups="sales_team.group_sale_salesman",
    )
    l10n_pt_has_active_doc_type = fields.Boolean(
        compute="_compute_l10n_pt_sale_history_info",
        groups="sales_team.group_sale_salesman",
    )
    l10n_pt_can_issue_document = fields.Boolean(compute="_compute_l10n_pt_can_issue")
    l10n_pt_doc_type_supported = fields.Boolean(compute="_compute_l10n_pt_can_issue")

    def write(self, vals):
        if vals.get("state") == "cancel":
            self._l10n_pt_check_order_cancellation()
        if "company_id" in vals:
            self.check_access("write")
            self.lock_for_update()
            changing_company = self.filtered(
                lambda order: order.company_id.id != vals["company_id"]
            )
            if changing_company._l10n_pt_sale_history():
                raise exceptions.UserError(
                    self.env._(
                        "You cannot change the company of an order "
                        "with fiscal documents."
                    )
                )
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_l10n_pt_sale_history(self):
        self.lock_for_update()
        if self._l10n_pt_sale_history():
            raise exceptions.UserError(
                self.env._("You cannot delete an order with fiscal documents.")
            )

    def _action_cancel(self):
        # Check before Sales changes any related draft invoices.
        self._l10n_pt_check_order_cancellation()
        return super()._action_cancel()

    def action_view_l10n_pt_fiscal_documents(self):
        """Open the user-readable fiscal history for this order."""
        self.ensure_one()
        self.check_access("read")
        self._l10n_pt_check_sales_group()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Fiscal Documents"),
            "res_model": "l10n_pt.fiscal.document",
            "view_mode": "list,form",
            "domain": [("l10n_pt_sale_order_id", "=", self.id)],
            "context": {"create": False},
        }

    def action_l10n_pt_issue_document(self):
        """Issue the selected type if there is no active document of that type."""
        return self._l10n_pt_issue_sale_document(additional=False)

    def action_l10n_pt_issue_additional_document(self):
        """Explicitly issue another fiscal document of the same type."""
        return self._l10n_pt_issue_sale_document(additional=True)

    def _l10n_pt_issue_sale_document(self, additional=False):
        """Check issuance eligibility and register the fiscal provider's result."""
        self.ensure_one()
        self._l10n_pt_check_sales_group()
        self.check_access("write")
        self.lock_for_update()

        doc_type = self.l10n_pt_doc_type
        if self.state not in _ISSUE_STATES.get(doc_type, ()):
            raise exceptions.UserError(
                self.env._(
                    "Select a fiscal document type allowed for this order's state."
                )
            )
        provider = self.company_id.l10n_pt_sale_provider_id
        if (
            self.company_id.account_fiscal_country_id.code != "PT"
            or not provider.active
            or provider.code not in provider._provider_codes()
        ):
            raise exceptions.UserError(
                self.env._("Configure an active sales provider for fiscal issuance.")
            )
        if doc_type not in provider._get_sale_document_types(self):
            raise exceptions.UserError(
                self.env._(
                    "The sales fiscal provider does not support type %(type)s.",
                    type=doc_type,
                )
            )
        if not provider._is_available(self):
            raise exceptions.UserError(
                self.env._("The sales fiscal provider is not available for this order.")
            )
        active = self._l10n_pt_sale_history(state="done").filtered_domain(
            [("doc_type", "=", doc_type)]
        )
        if active and not additional:
            raise exceptions.UserError(
                self.env._(
                    "An active fiscal document of this type already exists. Use "
                    "Issue Additional Document to issue another without annulling it."
                )
            )
        if additional and not active:
            raise exceptions.UserError(
                self.env._(
                    "Issue a fiscal document of this type before issuing "
                    "an additional one."
                )
            )

        self._l10n_pt_serialize_sale_history_change()
        vals = provider._issue_sale_fiscal_document(self)
        fiscal_document = self._l10n_pt_register_sale_document(provider, doc_type, vals)
        if fiscal_document in active:
            raise exceptions.UserError(
                self.env._("The provider returned an already active fiscal document.")
            )
        try:
            with self.env.cr.savepoint():
                fiscal_document.with_env(self.env)._l10n_pt_fetch_sale_pdf(
                    self, provider
                )
        except Exception:  # noqa: BLE001 - PDF failure must not undo issuance.
            _logger.warning("Could not save the fiscal PDF for sale order %s", self.id)
        return True

    def _l10n_pt_register_sale_document(self, provider, doc_type, vals):
        """Register the adapter's response under the order's fiscal identity."""
        self.ensure_one()
        if not vals.get("remote_id") or not str(vals.get("name") or "").strip():
            raise exceptions.UserError(
                self.env._(
                    "The provider did not return a fiscal document ID and number."
                )
            )
        # Strip caller-supplied defaults before privileged registration.
        # pylint: disable-next=context-overridden
        documents = self.env["l10n_pt.fiscal.document"].with_context(
            {
                key: value
                for key, value in self.env.context.items()
                if not key.startswith("default_")
            }
        )
        preview_url = self._l10n_pt_sale_preview_url(vals.get("preview_url"))
        document = documents._register_document(
            {
                **vals,
                "provider": provider.code,
                "company_id": self.company_id.id,
                "doc_type": doc_type,
                "document_kind": "commercial",
                "currency_id": self.currency_id.id,
                "amount_total": self.amount_total,
                "state": "done",
                "pdf_attachment_id": False,
                "preview_url": preview_url,
            },
            source=self,
        )
        if document.related_ref and document.related_ref != self:
            raise exceptions.UserError(
                self.env._(
                    "The provider returned a fiscal document linked to another record."
                )
            )
        if document.document_kind != "commercial":
            raise exceptions.UserError(
                self.env._("The provider returned a non-commercial fiscal document.")
            )
        if document.state != "done":
            raise exceptions.UserError(
                self.env._(
                    "The provider returned a fiscal document that was already annulled."
                )
            )
        if not document.related_ref:
            document.write(
                {
                    "related_ref": self,
                    "preview_url": preview_url,
                    "pdf_attachment_id": False,
                }
            )
        return document

    @api.model
    def _l10n_pt_sale_preview_url(self, url):
        """Accept only ordinary HTTP(S) provider preview links."""
        if isinstance(url, str) and not any(
            char.isspace() or ord(char) < 32 or char in "\\\x7f" for char in url
        ):
            try:
                parsed = urlsplit(url)
                if (
                    parsed.scheme in ("https", "http")
                    and parsed.hostname
                    and parsed.username is None
                    and parsed.password is None
                ):
                    return url
            except ValueError:
                return False
        return False

    @api.depends(
        "l10n_pt_sale_provider_id.active",
        "l10n_pt_sale_provider_id.code",
        "l10n_pt_doc_type",
        "company_id.account_fiscal_country_id.code",
        "state",
    )
    def _compute_l10n_pt_can_issue(self):
        for order in self:
            provider = order.l10n_pt_sale_provider_id
            order.l10n_pt_doc_type_supported = bool(
                provider
                and provider.code in provider._provider_codes()
                and order.l10n_pt_doc_type in provider._get_sale_document_types(order)
            )
            order.l10n_pt_can_issue_document = (
                provider.active
                and order.state in _ISSUE_STATES.get(order.l10n_pt_doc_type, ())
                and order.company_id.account_fiscal_country_id.code == "PT"
                and order.l10n_pt_doc_type_supported
                and provider._is_available(order)
            )

    @api.depends(
        "l10n_pt_sale_document_ids.state",
        "l10n_pt_sale_document_ids.doc_type",
        "l10n_pt_doc_type",
    )
    @api.depends_context("uid", "allowed_company_ids")
    def _compute_l10n_pt_sale_history_info(self):
        documents = self.env["l10n_pt.fiscal.document"]
        by_order = documents.search_fetch(
            [("l10n_pt_sale_order_id", "in", self.ids)],
            ["l10n_pt_sale_order_id", "state", "doc_type"],
        ).grouped("l10n_pt_sale_order_id")
        for order in self:
            history = by_order.get(order._origin, documents)
            order.l10n_pt_fiscal_document_count = len(history)
            order.l10n_pt_has_active_doc_type = any(
                doc.state == "done" and doc.doc_type == order.l10n_pt_doc_type
                for doc in history
            )

    def _l10n_pt_check_order_cancellation(self):
        """Prevent native cancellation while any issued row is still active."""
        self.check_access("write")
        self.lock_for_update()
        if self._l10n_pt_sale_history(state="done"):
            raise exceptions.UserError(
                self.env._(
                    "Annul the active fiscal documents before cancelling this order."
                )
            )

    def _l10n_pt_sale_history(self, state=None):
        """Read complete order history for business guards, not for display."""
        domain = [("l10n_pt_sale_order_id", "in", self.ids)]
        if state:
            domain.append(("state", "=", state))
        return self.env["l10n_pt.fiscal.document"].sudo().search(domain)

    def _l10n_pt_serialize_sale_history_change(self):
        """Version the locked order row without changing its field values."""
        self.ensure_one()
        # Under REPEATABLE READ, a lock alone cannot detect history created
        # after another transaction took its snapshot. Version the shared
        # order row so that transaction cannot act on stale fiscal history.
        self.env.cr.execute(
            SQL(
                "UPDATE %s SET write_date = write_date WHERE id = %s",
                SQL.identifier(self._table),
                self.id,
            )
        )

    def _l10n_pt_check_sales_group(self):
        if not (
            self.env.su or self.env.user.has_group("sales_team.group_sale_salesman")
        ):
            raise exceptions.AccessError(
                self.env._("Only Sales users can access fiscal sales documents.")
            )
