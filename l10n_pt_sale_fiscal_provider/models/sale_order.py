# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import logging
from urllib.parse import urlsplit

from odoo import api, exceptions, fields, models
from odoo.tools import SQL

_logger = logging.getLogger(__name__)

_SALEORDER_REPORT = "sale.report_saleorder"
_PROFORMA_REPORT = "sale.report_saleorder_pro_forma"


class SaleOrder(models.Model):
    _inherit = "sale.order"

    l10n_pt_sale_provider_id = fields.Many2one(
        related="company_id.l10n_pt_sale_provider_id",
        string="Provider for New Documents",
        readonly=True,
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
    l10n_pt_has_active_document = fields.Boolean(
        compute="_compute_l10n_pt_sale_history_info",
        groups="sales_team.group_sale_salesman",
    )
    l10n_pt_can_issue_document = fields.Boolean(compute="_compute_l10n_pt_can_issue")
    l10n_pt_doc_type_supported = fields.Boolean(compute="_compute_l10n_pt_can_issue")
    l10n_pt_pdf_uncertified = fields.Boolean(compute="_compute_l10n_pt_pdf_uncertified")
    l10n_pt_proforma_current = fields.Boolean(
        compute="_compute_l10n_pt_proforma_info",
        help="An active pro-forma fiscal document matches the order payload.",
    )
    l10n_pt_can_issue_proforma = fields.Boolean(
        compute="_compute_l10n_pt_proforma_info"
    )
    l10n_pt_primary_current = fields.Boolean(
        compute="_compute_l10n_pt_proforma_info",
        help="An active fiscal document of the order's current-stage type "
        "matches the order payload.",
    )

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
        """Issue a new fiscal document for the order's current stage.

        Every call consumes a new provider document number; it is the
        way to publish a new version after the order changed. Printing
        reuses the latest document while the order is unchanged.
        """
        self.ensure_one()
        doc_type = self._l10n_pt_primary_doc_type()
        if not doc_type:
            raise exceptions.UserError(
                self.env._(
                    "No fiscal document type is available for this order's state."
                )
            )
        self._l10n_pt_issue_sale_document(doc_type)
        return True

    def action_l10n_pt_issue_proforma(self):
        """Issue the pro-forma fiscal document backing the PRO FORMA send."""
        self.ensure_one()
        provider = self.company_id.l10n_pt_sale_provider_id
        doc_type = (
            provider._get_sale_document_type(self, _PROFORMA_REPORT)
            if provider
            else False
        )
        if not doc_type:
            raise exceptions.UserError(
                self.env._(
                    "No pro-forma document type is available for this order's state."
                )
            )
        self._l10n_pt_issue_sale_document(doc_type)
        return True

    def action_quotation_send(self):
        # EXTENDS sale - sending requires a current fiscal document when
        # the printed report has fiscal meaning and issuance is possible.
        report = (
            _PROFORMA_REPORT if self.env.context.get("proforma") else _SALEORDER_REPORT
        )
        for order in self:
            error = order._l10n_pt_required_document_error(report)
            if error:
                raise exceptions.UserError(error)
        return super().action_quotation_send()

    def _l10n_pt_sale_issuable(self, provider, doc_type):
        """Whether the provider can issue this document type for the order."""
        self.ensure_one()
        return bool(
            provider.active
            and provider.code in provider._provider_codes()
            and doc_type in provider._get_sale_document_types(self)
            and provider._is_available(self)
        )

    def _l10n_pt_required_document_error(self, report_name):
        """Error message when printing or sending requires issuance first.

        Returns ``False`` when the report has no fiscal meaning for the
        order, when a current document exists, or when issuance is not
        possible at all - printing then falls back to the uncertified
        render instead of deadlocking.
        """
        self.ensure_one()
        provider = self.company_id.l10n_pt_sale_provider_id
        if not provider or self.company_id.account_fiscal_country_id.code != "PT":
            return False
        if provider.quotation_policy != "manual":
            return False
        doc_type = provider._get_sale_document_type(self, report_name)
        if not doc_type:
            return False
        if not self._l10n_pt_sale_issuable(provider, doc_type):
            return False
        document = self._l10n_pt_active_sale_document(doc_type)
        if document and self._l10n_pt_sale_payload_matches(
            provider, doc_type, document
        ):
            return False
        if report_name == _PROFORMA_REPORT:
            return self.env._(
                "Issue the pro-forma fiscal document with Issue Proforma"
                " before printing or sending it."
            )
        return self.env._(
            "Issue the fiscal document with Issue Fiscal Document"
            " before printing or sending the order."
        )

    def _l10n_pt_sale_doc_type_for_report(self, report_name):
        """Map a printed sale report to its fiscal document type.

        The quotation report is an OR while the order is a quotation
        and an NE once confirmed; the pro-forma report is always a PF.
        """
        self.ensure_one()
        if report_name == _PROFORMA_REPORT:
            return "PF" if self.state in ("draft", "sent", "sale") else False
        if report_name == _SALEORDER_REPORT:
            if self.state in ("draft", "sent"):
                return "OR"
            if self.state == "sale":
                return "NE"
        return False

    def _l10n_pt_report_doc_type(self, report_name):
        """Doc type for this report, resolved through the order's provider."""
        self.ensure_one()
        provider = self.company_id.l10n_pt_sale_provider_id
        if provider:
            return provider._get_sale_document_type(self, report_name)
        if self.company_id.account_fiscal_country_id.code == "PT":
            return self._l10n_pt_sale_doc_type_for_report(report_name)
        return False

    def _l10n_pt_primary_doc_type(self):
        """Doc type of the order's own report for its current state."""
        self.ensure_one()
        provider = self.company_id.l10n_pt_sale_provider_id
        if not provider or self.company_id.account_fiscal_country_id.code != "PT":
            return False
        return provider._get_sale_document_type(self, _SALEORDER_REPORT)

    def _l10n_pt_active_sale_document(self, doc_type):
        """Latest active fiscal document of the given type, if any."""
        self.ensure_one()
        documents = self._l10n_pt_sale_history(state="done").filtered_domain(
            [("doc_type", "=", doc_type)]
        )
        if not documents:
            return self.env["l10n_pt.fiscal.document"]
        return max(documents, key=lambda doc: doc.id)

    def _l10n_pt_sale_payload_matches(self, provider, doc_type, document):
        """Whether the stored document still matches the order's payload."""
        try:
            current = provider._get_sale_payload_hash(self, doc_type)
        except exceptions.UserError:
            current = False
        # Untracked payloads and orders that no longer build one reuse
        # the stored document rather than consuming a new number.
        return not current or document.payload_hash == current

    def _l10n_pt_ensure_sale_document_pdf(self, document, provider):
        """Store the provider PDF on demand; failure keeps the native render."""
        if document.pdf_attachment_id:
            return
        try:
            with self.env.cr.savepoint():
                document.with_env(self.env)._l10n_pt_fetch_sale_pdf(self, provider)
        except Exception:  # noqa: BLE001 - PDF failure must not undo printing.
            _logger.info("Could not save the fiscal PDF for sale order %s", self.id)

    def _l10n_pt_ensure_report_document(self, report_name):
        """Return the current fiscal document backing this printed report.

        Printing never issues documents: a missing or outdated document
        blocks the print when issuance is possible, and falls back to
        the uncertified render when it is not. Returns ``False`` when
        the report has no fiscal meaning for this order.
        """
        self.ensure_one()
        provider = self.company_id.l10n_pt_sale_provider_id
        if not provider or self.company_id.account_fiscal_country_id.code != "PT":
            return False
        doc_type = provider._get_sale_document_type(self, report_name)
        if not doc_type:
            return False
        error = self._l10n_pt_required_document_error(report_name)
        if error:
            raise exceptions.UserError(error)
        document = self._l10n_pt_active_sale_document(doc_type)
        if (
            not (
                document
                and self._l10n_pt_sale_payload_matches(provider, doc_type, document)
            )
            and provider.quotation_policy == "on_print"
            and self._l10n_pt_sale_issuable(provider, doc_type)
        ):
            # On Print mode: printing or sending issues best-effort and
            # fetches the PDF in the same go. A failed issuance never
            # blocks the printout, which falls back to the uncertified
            # render.
            try:
                with self.env.cr.savepoint():
                    self._l10n_pt_issue_sale_document(doc_type)
            except Exception as error:  # noqa: BLE001 - best-effort issuance
                _logger.info(
                    "Print-time issuance failed for %s: %s",
                    self.display_name,
                    error,
                )
            document = self._l10n_pt_active_sale_document(doc_type)
        # Only a document whose payload still matches the order may back
        # the print; a stale document certifies content the order no
        # longer has, so the print degrades to the uncertified render.
        if not (
            document
            and self._l10n_pt_sale_payload_matches(provider, doc_type, document)
        ):
            return False
        self._l10n_pt_ensure_sale_document_pdf(document, provider)
        return document

    def _l10n_pt_issue_sale_document(self, doc_type):
        """Issue a new fiscal document of the given type.

        Every call consumes a new provider document number, so callers
        must have already decided that a new version is needed.
        """
        self.ensure_one()
        self._l10n_pt_check_sales_group()
        self.check_access("write")
        self.lock_for_update()

        provider = self.company_id.l10n_pt_sale_provider_id
        if (
            self.company_id.account_fiscal_country_id.code != "PT"
            or not provider.active
            or provider.code not in provider._provider_codes()
        ):
            raise exceptions.UserError(
                self.env._("Configure an active sales provider for fiscal issuance.")
            )
        if not doc_type or doc_type not in provider._get_sale_document_types(self):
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

        # Hash before the remote call: building the payload validates the
        # order and guarantees the stored hash matches what was issued.
        payload_hash = provider._get_sale_payload_hash(self, doc_type)
        preexisting = self._l10n_pt_sale_history(state="done").filtered_domain(
            [("doc_type", "=", doc_type)]
        )
        self._l10n_pt_serialize_sale_history_change()
        vals = provider._issue_sale_fiscal_document(self, doc_type)
        vals["payload_hash"] = payload_hash or False
        fiscal_document = self._l10n_pt_register_sale_document(provider, doc_type, vals)
        if fiscal_document in preexisting:
            raise exceptions.UserError(
                self.env._("The provider returned an already active fiscal document.")
            )
        self._l10n_pt_ensure_sale_document_pdf(fiscal_document, provider)
        self.message_post(
            body=self.env._(
                "Fiscal document %(name)s (type %(type)s) issued.",
                name=fiscal_document.name,
                type=doc_type,
            ),
            attachment_ids=fiscal_document.pdf_attachment_id.ids,
            subtype_xmlid="mail.mt_note",
        )
        return fiscal_document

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
        "state",
        "company_id.account_fiscal_country_id.code",
    )
    def _compute_l10n_pt_can_issue(self):
        for order in self:
            provider = order.l10n_pt_sale_provider_id
            doc_type = (
                provider._get_sale_document_type(order, _SALEORDER_REPORT)
                if provider
                else False
            )
            order.l10n_pt_doc_type_supported = bool(
                doc_type and doc_type in provider._get_sale_document_types(order)
            )
            order.l10n_pt_can_issue_document = (
                provider.active
                and order.company_id.account_fiscal_country_id.code == "PT"
                and order.l10n_pt_doc_type_supported
                and provider._is_available(order)
            )

    @api.depends(
        "l10n_pt_sale_document_ids.state",
        "l10n_pt_sale_document_ids.doc_type",
        "l10n_pt_sale_document_ids.payload_hash",
        "state",
        "order_line",
        "client_order_ref",
        "partner_invoice_id",
        "l10n_pt_sale_provider_id.active",
        "l10n_pt_sale_provider_id.code",
        "company_id.account_fiscal_country_id.code",
    )
    def _compute_l10n_pt_proforma_info(self):
        for order in self:
            provider = order.l10n_pt_sale_provider_id
            document = order._l10n_pt_active_sale_document("PF") if provider else False
            order.l10n_pt_proforma_current = bool(
                provider
                and document
                and order._l10n_pt_sale_payload_matches(provider, "PF", document)
            )
            primary_type = order._l10n_pt_primary_doc_type()
            primary_document = (
                order._l10n_pt_active_sale_document(primary_type)
                if provider and primary_type
                else False
            )
            order.l10n_pt_primary_current = bool(
                provider
                and primary_document
                and order._l10n_pt_sale_payload_matches(
                    provider, primary_type, primary_document
                )
            )
            doc_type = (
                provider._get_sale_document_type(order, _PROFORMA_REPORT)
                if provider
                else False
            )
            order.l10n_pt_can_issue_proforma = bool(
                provider.active
                and order.company_id.account_fiscal_country_id.code == "PT"
                and doc_type
                and doc_type in provider._get_sale_document_types(order)
                and provider._is_available(order)
            )

    @api.depends(
        "l10n_pt_sale_document_ids.state",
        "l10n_pt_sale_document_ids.doc_type",
        "state",
        "l10n_pt_sale_provider_id.code",
        "company_id.account_fiscal_country_id.code",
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
            doc_type = order._l10n_pt_primary_doc_type()
            order.l10n_pt_has_active_document = any(
                doc.state == "done" and doc.doc_type == doc_type for doc in history
            )

    @api.depends(
        "l10n_pt_sale_document_ids.state",
        "l10n_pt_sale_document_ids.doc_type",
        "l10n_pt_sale_document_ids.pdf_attachment_id",
        "company_id.l10n_pt_sale_provider_id",
    )
    @api.depends_context("l10n_pt_sale_print_doc_types")
    def _compute_l10n_pt_pdf_uncertified(self):
        print_types = dict(self.env.context.get("l10n_pt_sale_print_doc_types") or ())
        typed = self.filtered(lambda order: print_types.get(order.id))
        documents = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [
                    ("l10n_pt_sale_order_id", "in", typed.ids),
                    ("state", "=", "done"),
                ]
            )
            if typed
            else self.env["l10n_pt.fiscal.document"]
        )
        by_order = documents.grouped("l10n_pt_sale_order_id")
        for order in self:
            doc_type = print_types.get(order.id)
            history = by_order.get(order._origin, self.env["l10n_pt.fiscal.document"])
            active = sorted(
                (doc for doc in history if doc.doc_type == doc_type),
                key=lambda doc: doc.id,
            )
            document = active[-1] if active else self.env["l10n_pt.fiscal.document"]
            provider = order.company_id.l10n_pt_sale_provider_id
            order.l10n_pt_pdf_uncertified = bool(
                doc_type
                and provider
                and (
                    not document
                    or not document.pdf_attachment_id
                    or not order._l10n_pt_sale_payload_matches(
                        provider, doc_type, document
                    )
                )
            )

    def _l10n_pt_sale_report_pdf_attachment(self, report_name):
        """Certified PDF to stream for this printed report, if stored."""
        self.ensure_one()
        doc_type = self._l10n_pt_report_doc_type(report_name)
        if not doc_type:
            return None
        document = self._l10n_pt_active_sale_document(doc_type)
        if not (document and document.pdf_attachment_id):
            return None
        provider = self.company_id.l10n_pt_sale_provider_id
        if provider and not self._l10n_pt_sale_payload_matches(
            provider, doc_type, document
        ):
            # The stored PDF no longer matches the order; render uncertified
            # rather than stream a stale certified document.
            return None
        return document.pdf_attachment_id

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
