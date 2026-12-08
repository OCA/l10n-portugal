# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
# Reference: https://faturacerto.pt/documentacao/api (OpenAPI 3.1)


import logging

from odoo import exceptions, fields, models

_logger = logging.getLogger(__name__)


# pylint: disable=consider-merging-classes-inherited
class L10nPtFiscalProviderFaturacerto(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    def _supports_document_series(self, document):
        if self.code != "faturacerto":
            return super()._supports_document_series(document)
        return bool(document and self._get_document_type(document))

    def _sync_document_series(self):
        """Mirror FaturaCerto series into ``l10n_pt.fiscal.series``.

        Fetches every series of the company in one unfiltered call —
        the API tags each with its ``tipo_documento`` (FT, FR, NC, ...)
        — and upserts the mirror. New records start ``active``; the
        flag is left untouched on later syncs so a stored choice is
        honored. Series missing from the response are deactivated.
        """
        company = self.env.company
        if self.code != "faturacerto":
            return super()._sync_document_series()
        self.ensure_one()
        if not company.sudo().l10n_pt_faturacerto_api_key:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto API key is not configured on company %(company)s.",
                    company=company.display_name,
                )
            )
        provider_record = self
        environment = company.l10n_pt_faturacerto_environment
        Series = self.env["l10n_pt.fiscal.series"].sudo()
        # active_test must be off: inactive mirrors still occupy the
        # (provider, company, remote_code) slot and must be updated, not
        # duplicated.
        existing = {
            series.remote_code: series
            for series in Series.with_context(active_test=False).search(
                [
                    ("provider_id", "=", provider_record.id),
                    ("company_id", "=", company.id),
                ]
            )
        }
        result = self._request(company, environment, "GET", "series")
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, list):
            raise exceptions.UserError(
                self.env._("FaturaCerto returned an unexpected series list.")
            )
        valid_doc_types = {
            code for code, _label in Series._selection_l10n_pt_doc_type()
        }
        seen = set()
        to_create = {}
        written = 0
        for serie in data:
            if not isinstance(serie, dict) or not serie.get("id"):
                continue
            remote_code = str(serie["id"])
            seen.add(remote_code)
            # The queried list is unfiltered: trust the echoed type, but
            # skip codes outside the AT vocabulary rather than fail the
            # whole sync on a type this Odoo version does not know.
            doc_type = serie.get("tipo_documento")
            if doc_type not in valid_doc_types:
                _logger.info(
                    "FaturaCerto series %s skipped: unknown doc_type %r",
                    remote_code,
                    doc_type,
                )
                continue
            code = serie.get("codigo") or remote_code
            ano = serie.get("ano")
            vals = {
                "provider_id": provider_record.id,
                "company_id": company.id,
                "remote_code": remote_code,
                "code": code,
                "doc_type": doc_type,
                "name": f"{code} ({ano})" if ano else code,
                "metadata": serie,
            }
            if series := existing.get(remote_code):
                series.write(vals)
            else:
                to_create[remote_code] = vals
            written += 1
        if to_create:
            for series in Series.create(list(to_create.values())):
                existing[series.remote_code] = series
        Series.search(
            [
                ("provider_id", "=", provider_record.id),
                ("company_id", "=", company.id),
                ("active", "=", True),
                ("remote_code", "not in", list(seen)),
            ]
        ).write({"active": False})
        return written

    # -- Series -------------------------------------------------------------

    @staticmethod
    def _series_is_issuable(serie, on_date=None, environment="production"):
        """Return True when a remote series can issue on ``on_date``.

        Series are annual: ``valida_ate`` bounds their validity (the
        year end of ``ano`` when absent), and ``estado_at`` must not be
        a terminal AT state (finalized or annulled). Production also
        requires AT communication (``comunicada``); the sandbox has no
        real AT, so uncommunicated series stay issuable there for
        testing. Defaults to today, which is what the sync mirror
        needs; issuance passes the date the document is issued on so
        backdated documents can use their own year's series.
        """
        on_date = on_date or fields.Date.today()
        if serie.get("estado_at") not in (None, "A"):
            return False
        if valida_ate := serie.get("valida_ate"):
            if fields.Date.to_date(valida_ate) < on_date:
                return False
        elif (ano := serie.get("ano")) and on_date.year != ano:
            return False
        communicated = environment == "sandbox" or serie.get("comunicada") is True
        return bool(
            serie.get("id")
            and serie.get("ativa", True)
            and communicated
            and serie.get("tipo_serie", "N") == "N"
            and serie.get("encerrada") is not True
        )

    def _series_candidates(self, document, doc_type, on_date):
        """Return the series issuable for a document type on ``on_date``.

        Series are annual and communicated out of band; the API
        advises resolving them at runtime instead of storing ids. Only
        issuable, non-recovery series qualify.
        """
        document.ensure_one()
        environment = self._document_environment(document)
        result = self._request(
            document.company_id,
            environment,
            "GET",
            "series",
            params={"tipo_documento": doc_type, "ativa": "true"},
        )
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, list):
            raise exceptions.UserError(
                self.env._("FaturaCerto returned an unexpected series list.")
            )
        return [
            serie
            for serie in data
            if isinstance(serie, dict)
            and self._series_is_issuable(serie, on_date, environment)
        ]

    def _resolve_series(self, document, doc_type, on_date=None):
        """Resolve the serie_id for a document type at issuance time.

        A series chosen on the document wins over the journal pin, which
        wins over the newest issuable, non-recovery series.
        The document-level choice only applies to its own document type.
        Chosen series are local mirrors; their ``remote_code`` must
        still resolve to an issuable remote series. ``on_date`` is the
        date the document is issued on, defaulting to the move date.
        """
        document.ensure_one()
        # ``date`` only exists on account sources; stock pickings pass
        # ``on_date`` explicitly.
        on_date = (
            on_date
            or getattr(document, "date", None)
            or fields.Date.context_today(document)
        )
        series = document._l10n_pt_doc_series_for(doc_type)
        remote_code = series.remote_code if series else ""
        candidates = self._series_candidates(document, doc_type, on_date)
        if remote_code:
            matches = [
                serie for serie in candidates if str(serie.get("id")) == remote_code
            ]
            if len(matches) != 1:
                raise exceptions.UserError(
                    self.env._(
                        "FaturaCerto series %(series)s for %(type)s on "
                        "%(doc)s is not issuable; "
                        "check the series in FaturaCerto.",
                        series=series.display_name,
                        type=doc_type,
                        doc=document.display_name,
                    )
                )
            return int(matches[0]["id"])
        if not candidates:
            raise exceptions.UserError(
                self.env._(
                    "No issuable %(type)s series exists in "
                    "FaturaCerto for company %(company)s; create and "
                    "communicate one first.",
                    type=doc_type,
                    company=document.company_id.display_name,
                )
            )
        doc_year = on_date.year
        candidates.sort(
            key=lambda serie: (
                serie.get("ano") == doc_year,
                serie.get("ano") or 0,
                serie.get("id") or 0,
            ),
            reverse=True,
        )
        return int(candidates[0]["id"])
