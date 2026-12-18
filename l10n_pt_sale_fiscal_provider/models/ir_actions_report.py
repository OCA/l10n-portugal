# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from io import BytesIO

from odoo import models

_SALEORDER_REPORT = "sale.report_saleorder"
_PROFORMA_REPORT = "sale.report_saleorder_pro_forma"
_SALE_REPORTS = {_SALEORDER_REPORT, _PROFORMA_REPORT}


class IrActionsReport(models.Model):
    _inherit = "ir.actions.report"

    def _render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        # EXTENDS base
        report = self._get_report(report_ref)
        if report.report_name in _SALE_REPORTS and res_ids:
            if isinstance(res_ids, int):
                res_ids = [res_ids]
            print_types = []
            for order in self.env["sale.order"].browse(res_ids).exists():
                doc_type = order._l10n_pt_report_doc_type(report.report_name)
                if doc_type:
                    print_types.append((order.id, doc_type))
                    order._l10n_pt_ensure_report_document(report.report_name)
            # The print context tells l10n_pt_pdf_uncertified which
            # document type each order is being printed as. Context
            # values must stay hashable for depends_context caches.
            self = self.with_context(  # noqa: PLW0642 - context for super()
                l10n_pt_sale_print_doc_types=tuple(print_types)
            )
        return super()._render_qweb_pdf(report_ref, res_ids=res_ids, data=data)

    def _render_qweb_pdf_prepare_streams(self, report_ref, data, res_ids=None):
        # EXTENDS base
        report = self._get_report(report_ref)
        if not res_ids or report.report_name not in _SALE_REPORTS:
            return super()._render_qweb_pdf_prepare_streams(
                report_ref, data, res_ids=res_ids
            )
        if isinstance(res_ids, int):
            res_ids = [res_ids]

        # Orders backed by a fiscal document stream the stored provider
        # PDF; the rest fall through to the native render, marked via
        # l10n_pt_pdf_uncertified.
        orders = {
            order.id: order for order in self.env["sale.order"].browse(res_ids).exists()
        }
        streams = {}
        native_ids = []
        for res_id in res_ids:
            order = orders.get(res_id)
            attachment = (
                order._l10n_pt_sale_report_pdf_attachment(report.report_name)
                if order
                else None
            )
            if attachment:
                streams[res_id] = {
                    "stream": BytesIO(bytes(attachment.raw)),
                    "attachment": attachment,
                }
            else:
                native_ids.append(res_id)
        if not streams:
            return super()._render_qweb_pdf_prepare_streams(
                report_ref, data, res_ids=res_ids
            )
        if native_ids:
            streams.update(
                super()._render_qweb_pdf_prepare_streams(
                    report_ref, data, res_ids=native_ids
                )
            )
        # Restore the requested order and retain any unsplit native PDF.
        ordered = {res_id: streams[res_id] for res_id in res_ids if res_id in streams}
        ordered.update(streams)
        return ordered
