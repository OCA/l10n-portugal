# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import logging

from odoo import api, exceptions, fields, models

_logger = logging.getLogger(__name__)


class L10nPtFiscalSeries(models.Model):
    """Local mirror of a fiscal series exposed by a document provider.

    Records are written exclusively by provider sync
    (``l10n_pt.fiscal.provider._sync_document_series``); ``remote_code``
    carries the provider-native identifier used at issuance.
    """

    _name = "l10n_pt.fiscal.series"
    _description = "Legal Document Series"
    _order = "company_id, provider_code, doc_type, code, id"

    provider_id = fields.Many2one(
        "l10n_pt.fiscal.provider",
        string="Legal Document Provider",
        required=True,
        ondelete="cascade",
        index=True,
    )
    provider_code = fields.Selection(
        related="provider_id.code",
        store=True,
        index=True,
        string="Provider",
    )
    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    remote_code = fields.Char(
        string="Provider Series Code",
        required=True,
        help="Provider-native series identifier sent at issuance.",
    )
    code = fields.Char(required=True)
    doc_type = fields.Selection(
        selection="_selection_l10n_pt_doc_type",
        help="AT document type this series serves. Empty means the "
        "series serves every document type.",
    )
    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    metadata = fields.Json(
        help="Provider-specific series attributes kept for display "
        "and debugging (year, AT state, recovery flag, ...).",
    )

    _unique_remote = models.Constraint(
        "UNIQUE(provider_id, company_id, remote_code)",
        "A provider series can only be mirrored once per company.",
    )

    @api.model
    def _selection_l10n_pt_doc_type(self):
        """The fiscal document registry owns the canonical AT document
        type vocabulary."""
        return self.env["l10n_pt.fiscal.document"]._selection_l10n_pt_doc_type()

    def action_sync_from_providers(self):
        """Sync series for every provider configured on this company's journals."""
        # Public RPC entry point (list header button): gate to internal
        # users: the sync writes with sudo() and calls provider APIs.
        if not self.env.user.has_group("base.group_user"):
            raise exceptions.AccessError(
                self.env._("Only internal users can synchronize document series.")
            )
        providers = self._l10n_pt_series_sync_providers()
        if not providers:
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": self.env._("Document series"),
                    "message": self.env._(
                        "No legal document provider is configured on this company."
                    ),
                    "type": "warning",
                },
            }
        failures = 0
        written = 0
        for provider in providers:
            try:
                written += provider._sync_document_series() or 0
            except Exception as error:  # noqa: BLE001 - report per provider
                failures += 1
                _logger.warning(
                    "Document series sync failed for provider %s: %s",
                    provider.code,
                    error,
                )
        if failures:
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": self.env._("Document series"),
                    "message": self.env._(
                        "Series sync failed for %(count)s provider(s); "
                        "check their configuration.",
                        count=failures,
                    ),
                    "type": "warning",
                },
            }
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Document series"),
                "message": self.env._(
                    "Series synchronized for the configured providers "
                    "(%(count)s records).",
                    count=written,
                ),
                "type": "success",
            },
        }

    def _l10n_pt_series_sync_providers(self):
        """Providers configured on this company's fiscal sources.

        Bridge modules extend this with their own configuration
        records (e.g. stock operation types).
        """
        journals = self.env["account.journal"].search(
            [
                ("company_id", "=", self.env.company.id),
                ("l10n_pt_doc_provider_id", "!=", False),
            ]
        )
        return journals.mapped("l10n_pt_doc_provider_id").filtered(
            lambda provider: provider.code in provider._provider_codes()
        )
