# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# Copyright (C) 2026 Odoo S.A.
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

# Mirrors l10n_pt_certification (Odoo WIP, PR odoo/odoo#296355);
# drop when the core module lands.
from odoo import api, fields, models
from odoo.exceptions import ValidationError

L10N_PT_TAX_REGIONS_SELECTION = [
    ("PT-ALL", "All Regions"),
    ("PT", "Mainland Portugal"),
    ("PT-MA", "Madeira"),
    ("PT-AC", "Azores"),
]

L10N_PT_TAX_CATEGORIES_SELECTION = [
    ("N", "Normal"),
    ("I", "Intermediate"),
    ("R", "Reduced"),
    ("E", "Exempt"),
]

# The AT table of VAT exemption reasons, v4.0 (2026-06-18), referenced by
# Portaria 302/2016: each code with the mention printed on the document and
# exported as the SAF-T TaxExemptionReason (6 to 60 characters), plus the
# legal basis (the same table's "Norma aplicável") telling apart the codes
# that share a mention, shown where the code is chosen. e-Fatura rejects a
# code outside the current table (FAQ 5002).
# https://info.portaldasfinancas.gov.pt/pt/apoio_ao_contribuinte/Negocios/Faturacao/Regras_mecanismos_comunicacao/e_Fatura/e_Fatura_Comunicacao_elementos_docs_faturacao_2022_seguintes/Documents/Tabela_Codigos_Motivo_Isencao.pdf
L10N_PT_TAX_EXEMPTION_REASONS = [
    # code, mention printed on the document, legal basis (None when the
    # mention already identifies the code)
    ("M01", "Artigo 16.º n.º 6 do CIVA", None),
    ("M02", "Artigo 6.º do Decreto-Lei n.º 198/90, de 19 de junho", None),
    ("M04", "Isento artigo 13.º do CIVA", None),
    ("M05", "Isento artigo 14.º do CIVA", None),
    ("M06", "Isento artigo 15.º do CIVA", None),
    ("M07", "Isento artigo 9.º do CIVA", None),
    ("M09", "IVA – não confere direito a dedução", None),
    ("M10", "IVA – regime de isenção", None),
    ("M11", "Regime particular do tabaco", None),
    ("M12", "Regime da margem de lucro – Agências de viagens", None),
    ("M13", "Regime da margem de lucro – Bens em segunda mão", None),
    ("M14", "Regime da margem de lucro – Objetos de arte", None),
    # The table's own mention, with spaces around the dash, is 61 characters:
    # one over the SAF-T's limit.
    ("M15", "Regime da margem de lucro–Objetos de coleção e antiguidades", None),
    ("M16", "Isento artigo 14.º do RITI", None),
    ("M19", "Outras isenções", None),
    ("M20", "IVA – regime forfetário", None),
    ("M21", "IVA – não confere direito à dedução", None),
    ("M25", "Mercadorias à consignação", None),
    ("M26", "Isenção de IVA com direito à dedução no cabaz alimentar", None),
    ("M30", "IVA – autoliquidação", "art. 2.º n.º 1 i) CIVA"),
    ("M31", "IVA – autoliquidação", "art. 2.º n.º 1 j) CIVA"),
    ("M32", "IVA – autoliquidação", "art. 2.º n.º 1 l) CIVA"),
    ("M33", "IVA – autoliquidação", "art. 2.º n.º 1 m) CIVA"),
    ("M34", "IVA – autoliquidação", "art. 2.º n.º 1 n) CIVA"),
    (
        "M35",
        "IVA – autoliquidação",
        "art. 2.º n.º 1 j) CIVA, verba 2.42 da lista I, from 2026-07-01",
    ),
    ("M40", "IVA – autoliquidação", "art. 6.º n.º 6 a) CIVA"),
    ("M41", "IVA – autoliquidação", "art. 8.º n.º 3 RITI"),
    ("M42", "IVA – autoliquidação", "DL 21/2007"),
    ("M43", "IVA – autoliquidação", "DL 362/99"),
    ("M44", "IVA – Regras específicas – artigo 6.º", None),
    ("M45", "IVA – regime transfronteiriço de isenção", None),
    ("M46", "IVA – e-TaxFree", None),
    ("M99", "Não sujeito ou não tributado", None),
]

# The selection label is the code and its mention, plus the legal basis
# when the mention alone does not identify the code.
L10N_PT_TAX_EXEMPTION_REASONS_SELECTION = [
    (code, f"{code} - {mention}" + (f" ({basis})" if basis else ""))
    for code, mention, basis in L10N_PT_TAX_EXEMPTION_REASONS
]


class AccountTax(models.Model):
    _inherit = "account.tax"

    l10n_pt_tax_exemption_reason = fields.Selection(
        string="Tax Exemption Reason (PT)",
        selection=L10N_PT_TAX_EXEMPTION_REASONS_SELECTION,
    )

    # country_id is a stored computed field: depending on it would
    # re-validate every PT tax whenever the company's fiscal country is
    # recomputed, including chart-template exempt taxes that legitimately
    # have no reason yet. The check still reads country_code at write
    # time, so PT taxes are still covered.
    @api.constrains("l10n_pt_tax_exemption_reason", "amount", "amount_type")
    def _validate_l10n_pt_tax_exemption_reason(self):
        """
        According to Portugal's tax authority: "The program should ensure
        the enforceability for the user to present a reason for not
        assessing tax, if it is the case." (Despacho 8632/2014 3.2.6).
        Checked whenever the reason, rate, type or country changes, so a
        PT tax cannot become 0 % without one.
        """
        # Chart template data cannot pick a reason; exempt taxes loaded
        # this way stay unset until a user chooses one. The posting check
        # on account.move still blocks invoices using them.
        if self.env.context.get("chart_template_load"):
            return
        if taxes := self.filtered(lambda tax: tax._l10n_pt_lacks_exemption_reason()):
            raise ValidationError(
                self.env._(
                    "Exempt taxes require an exemption reason: set one on %(taxes)s.",
                    taxes=", ".join(taxes.mapped("name")),
                )
            )

    def _l10n_pt_lacks_exemption_reason(self):
        """
        Whether this PT tax charges nothing without saying why (a group
        of taxes charges its children).
        """
        self.ensure_one()
        return (
            self.country_code == "PT"
            and self.amount_type != "group"
            and self.amount == 0
            and not self.l10n_pt_tax_exemption_reason
        )
