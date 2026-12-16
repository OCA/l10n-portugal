# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, exceptions, fields, models


class StockPickingType(models.Model):
    _inherit = "stock.picking.type"

    # Operation types play the same role journals play for invoices:
    # they hold the fiscal configuration (provider, document type and
    # default series) that pickings snapshot at creation.
    l10n_pt_doc_provider_id = fields.Many2one(
        "l10n_pt.fiscal.provider",
        string="Legal Document Provider",
        ondelete="restrict",
        help="Legal document service used for deliveries of this operation type.",
    )
    l10n_pt_doc_enabled = fields.Boolean(
        compute="_compute_l10n_pt_doc_enabled",
        help="Set when the selected provider is configured on the company.",
    )
    l10n_pt_doc_type = fields.Selection(
        selection="_selection_l10n_pt_doc_type",
        string="Legal Document Type",
        help="AT document type issued for deliveries of this operation "
        "type (transport documents). Empty lets the provider decide.",
    )
    # Char mirror of the company's fiscal country code: pyExpr cannot
    # dereference `.code` on an empty `account_fiscal_country_id`, so
    # views compare this field instead.
    l10n_pt_fiscal_country_code = fields.Char(
        string="Fiscal Country Code",
        related="company_id.account_fiscal_country_id.code",
        readonly=True,
    )
    l10n_pt_doc_series_id = fields.Many2one(
        "l10n_pt.fiscal.series",
        string="Document Series",
        ondelete="restrict",
        domain="[('provider_id', '=', l10n_pt_doc_provider_id), "
        "('company_id', '=', company_id), ('active', '=', True), "
        "('doc_type', '!=', False), ('doc_type', '=', l10n_pt_doc_type)]",
        check_company=True,
        help="Default series for the documents issued by this operation "
        "type. Empty resolves the provider's own default at issuance "
        "time.",
    )

    @api.model
    def _selection_l10n_pt_doc_type(self):
        """Transport document types an operation type can issue.

        The fiscal document registry owns the canonical AT vocabulary;
        operation types only offer the transport family (guias).
        """
        labels = dict(self.env["l10n_pt.fiscal.document"]._selection_l10n_pt_doc_type())
        return [
            (code, labels[code])
            for code in ("GT", "GR", "GA", "GC", "GD")
            if code in labels
        ]

    @api.constrains("l10n_pt_doc_provider_id", "l10n_pt_doc_type")
    def _check_l10n_pt_doc_config(self):
        # The form hides the document type without a provider; keep the
        # backend honest for RPC writes too. A provider without a type
        # is ambiguous — every operation type issues one kind of
        # transport document.
        for picking_type in self:
            if picking_type.l10n_pt_doc_provider_id and (
                not picking_type.l10n_pt_doc_type
            ):
                raise exceptions.UserError(
                    self.env._(
                        "Select a legal document type on operation type "
                        "%(type)s before setting a legal document provider.",
                        type=picking_type.display_name,
                    )
                )
            if picking_type.l10n_pt_doc_type and (
                not picking_type.l10n_pt_doc_provider_id
            ):
                raise exceptions.UserError(
                    self.env._(
                        "Legal document type on operation type %(type)s "
                        "requires a legal document provider.",
                        type=picking_type.display_name,
                    )
                )

    @api.constrains("l10n_pt_doc_provider_id")
    def _check_l10n_pt_doc_provider_country(self):
        # Mirror the journal rule: fiscal providers only apply to
        # Portuguese companies.
        for picking_type in self.filtered("l10n_pt_doc_provider_id"):
            if picking_type.company_id.account_fiscal_country_id.code != "PT":
                raise exceptions.UserError(
                    self.env._(
                        "Legal document providers can only be set on "
                        "operation types of Portuguese companies."
                    )
                )

    @api.depends("l10n_pt_doc_provider_id", "company_id")
    def _compute_l10n_pt_doc_enabled(self):
        for picking_type in self:
            provider = picking_type.l10n_pt_doc_provider_id
            picking_type.l10n_pt_doc_enabled = bool(
                provider
                and provider.code in provider._provider_codes()
                and provider._is_available(picking_type)
            )

    def _l10n_pt_doc_series(self, doc_type):
        """Return the operation type's pinned series for ``doc_type``.

        An operation type issues a single document type, so a single
        pin suffices; it only serves documents of its own ``doc_type``
        — a GT pin never serves GR deliveries. Only series of the
        operation type's provider and company qualify. Providers
        revalidate the ``remote_code`` against the live API at
        issuance.
        """
        self.ensure_one()
        series = self.l10n_pt_doc_series_id
        if (
            not series
            or series.provider_id != self.l10n_pt_doc_provider_id
            or series.company_id != self.company_id
            or series.doc_type != doc_type
        ):
            return self.env["l10n_pt.fiscal.series"]
        return series

    def write(self, vals):
        # Clearing the provider also clears the dependent document
        # type and series pin: the pairing constraint would otherwise
        # block the write while the (now hidden) fields keep their
        # values.
        if "l10n_pt_doc_provider_id" in vals and not vals["l10n_pt_doc_provider_id"]:
            vals = {
                **vals,
                "l10n_pt_doc_type": False,
                "l10n_pt_doc_series_id": False,
            }
        # Provider changes refresh unissued draft pickings on the
        # operation type; validated and issued pickings keep their
        # stored values.
        previous = (
            {
                picking_type.id: picking_type.l10n_pt_doc_provider_id.id
                for picking_type in self
            }
            if "l10n_pt_doc_provider_id" in vals
            else {}
        )
        res = super().write(vals)
        for picking_type in self:
            if (
                picking_type.id not in previous
                or previous[picking_type.id] == picking_type.l10n_pt_doc_provider_id.id
            ):
                continue
            pickings = self.env["stock.picking"].search(
                [
                    ("picking_type_id", "=", picking_type.id),
                    ("state", "!=", "cancel"),
                    ("l10n_pt_doc_id", "=", False),
                    (
                        "l10n_pt_doc_provider_id",
                        "!=",
                        picking_type.l10n_pt_doc_provider_id.id or False,
                    ),
                ]
            )
            pickings._l10n_pt_refresh_doc_defaults()
        return res
