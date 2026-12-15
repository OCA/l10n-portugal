# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from io import BytesIO

from odoo import models


class IrActionsReport(models.Model):
    _inherit = "ir.actions.report"

    def _render_qweb_pdf_prepare_streams(self, report_ref, data, res_ids=None):
        if not res_ids:
            return super()._render_qweb_pdf_prepare_streams(
                report_ref, data, res_ids=res_ids
            )
        report = self._get_report(report_ref)
        records = self.env[report.model].browse(res_ids)
        if "l10n_pt_doc_id" not in records._fields:
            return super()._render_qweb_pdf_prepare_streams(
                report_ref, data, res_ids=res_ids
            )

        # Records backed by a fiscal document are never fetched here:
        # only the PDF already stored on the record or its fiscal
        # document registry row is streamed. Records without a stored
        # PDF fall through to the normal render, marked via
        # l10n_pt_pdf_uncertified.
        streams = {}
        native_ids = []
        for record in records:
            if attachment := record._l10n_pt_report_pdf_attachment():
                streams[record.id] = {
                    "stream": BytesIO(bytes(attachment.raw)),
                    "attachment": attachment,
                }
            else:
                native_ids.append(record.id)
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
