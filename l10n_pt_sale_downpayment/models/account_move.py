# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import Command, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_amount, format_list


class AccountMove(models.Model):
    _inherit = "account.move"

    l10n_pt_advance_payment_invoice_id = fields.Many2one(
        "account.move",
        string="Advance Payment Invoice",
        index=True,
        copy=False,
        readonly=True,
        check_company=True,
    )
    l10n_pt_advance_payment_credit_note_ids = fields.One2many(
        "account.move",
        "l10n_pt_advance_payment_invoice_id",
        string="Advance Payment Credit Notes",
    )

    # Refusing deletion is the point of this override.
    # pylint: disable=no-raise-unlink
    def unlink(self):
        # A linked credit note is the advance deduction on the invoice
        # consuming it; deleting it would silently charge the advance twice.
        consumed = self._l10n_pt_credit_notes_with_active_invoices()
        if consumed:
            raise UserError(
                self.env._(
                    "Advance payment credit notes %(credit_notes)s are used by "
                    "active invoices %(invoices)s and cannot be deleted. "
                    "Cancel those invoices first.",
                    credit_notes=format_list(self.env, consumed.mapped("name")),
                    invoices=format_list(
                        self.env,
                        consumed.l10n_pt_advance_payment_invoice_id.mapped("name"),
                    ),
                )
            )
        return super().unlink()

    def action_post(self):
        # Applied advance payments must be credited before the invoice
        # is validated, or the customer is charged for them twice.
        cancelled_credit_notes = self.l10n_pt_advance_payment_credit_note_ids.filtered(
            lambda move: move.state == "cancel"
        )
        if cancelled_credit_notes:
            raise UserError(
                self.env._(
                    "Advance payment credit notes %(credit_notes)s are cancelled "
                    "and cannot apply the advance payment. Cancel or delete the "
                    "invoice and invoice the sales order again.",
                    credit_notes=format_list(
                        self.env, cancelled_credit_notes.mapped("name")
                    ),
                )
            )
        credit_notes = self._get_l10n_pt_advance_payment_credit_notes()
        if credit_notes:
            wizard = self.env["l10n.pt.advance.payment.confirm"].create(
                {
                    "move_ids": [Command.set(self.ids)],
                    "credit_note_ids": [Command.set(credit_notes.ids)],
                }
            )
            return {
                "name": self.env._("Confirm Advance Payment Credit Note"),
                "type": "ir.actions.act_window",
                "res_model": "l10n.pt.advance.payment.confirm",
                "res_id": wizard.id,
                "view_mode": "form",
                "target": "new",
            }
        self._l10n_pt_create_advance_payment_notes()
        res = super().action_post()
        credit_notes = self.filtered("l10n_pt_advance_payment_invoice_id")
        credit_notes |= self.l10n_pt_advance_payment_credit_note_ids
        for credit_note in credit_notes.filtered(lambda move: move.state == "posted"):
            credit_note._reconcile_advance_payment()
        return res

    def action_confirm_l10n_pt_advance_payment_credit_notes(self):
        # Quick action for the draft invoice banner: post the pending
        # advance payment credit notes without posting the invoice.
        for move in self:
            move._get_l10n_pt_advance_payment_credit_notes().action_post()

    def button_cancel(self):
        # Cancelling a linked credit note removes the advance deduction
        # while the invoice consuming it still exists.
        consumed = self._l10n_pt_credit_notes_with_active_invoices()
        if consumed:
            raise UserError(
                self.env._(
                    "Advance payment credit notes %(credit_notes)s are used by "
                    "active invoices %(invoices)s and cannot be cancelled. "
                    "Cancel those invoices first.",
                    credit_notes=format_list(self.env, consumed.mapped("name")),
                    invoices=format_list(
                        self.env,
                        consumed.l10n_pt_advance_payment_invoice_id.mapped("name"),
                    ),
                )
            )
        return super().button_cancel()

    def _get_alerts(self):
        alerts = super()._get_alerts()
        credit_notes = self._get_l10n_pt_advance_payment_credit_notes()
        if credit_notes:
            alerts["l10n_pt_advance_payment_credit_note"] = {
                "level": "warning",
                "message": (
                    self.env._("Advance Payment credit note to confirm")
                    if len(credit_notes) == 1
                    else self.env._("Advance Payment credit notes to confirm")
                ),
                "action_text": (
                    self.env._("Confirm credit note")
                    if len(credit_notes) == 1
                    else self.env._("Confirm credit notes")
                ),
                "action_call": (
                    "account.move",
                    "action_confirm_l10n_pt_advance_payment_credit_notes",
                    self.ids,
                ),
            }
        return alerts

    def _l10n_pt_create_advance_payment_notes(self):
        """Create the customer-facing notes when final invoices are validated."""
        note_values = []
        for invoice in self.filtered(lambda move: move.state == "draft"):
            credit_notes = invoice.l10n_pt_advance_payment_credit_note_ids.filtered(
                lambda credit_note: credit_note.state != "cancel"
            )
            if not credit_notes or any(
                credit_note.state != "posted" for credit_note in credit_notes
            ):
                continue
            downpayment_invoices = credit_notes.reversed_entry_id
            language = invoice.partner_id.lang or invoice.env.user.lang
            name = invoice.with_context(
                lang=language
            )._l10n_pt_format_advance_payment_note(downpayment_invoices, credit_notes)
            notes = invoice.invoice_line_ids.filtered("l10n_pt_is_advance_payment_note")
            if notes:
                notes.write({"name": name})
                continue
            note_values.append(
                invoice._l10n_pt_prepare_advance_payment_note_values(name)
            )
        if note_values:
            self.env["account.move.line"].create(note_values)

    def _l10n_pt_prepare_advance_payment_note_values(self, name):
        """Return the values creating the customer-facing advance note."""
        self.ensure_one()
        return {
            "move_id": self.id,
            "display_type": "line_note",
            "name": name,
            "l10n_pt_is_advance_payment_note": True,
            "quantity": 0,
            "price_unit": 0,
        }

    def _l10n_pt_format_advance_payment_note(self, downpayment_invoices, credit_notes):
        """Return the customer-facing explanation for the credited advances."""
        self.ensure_one()
        credited_amount = sum(credit_notes.mapped("amount_total"))
        values = {
            "amount": format_amount(self.env, credited_amount, self.currency_id),
            "invoices": format_list(self.env, downpayment_invoices.mapped("name")),
            "open_amount": format_amount(
                self.env,
                self.amount_total - credited_amount,
                self.currency_id,
            ),
            "credit_notes": format_list(self.env, credit_notes.mapped("name")),
        }
        if len(credit_notes) == 1:
            return self.env._(
                "Advance payment of %(amount)s already invoiced "
                "(%(invoices)s) and credited by credit note %(credit_notes)s; "
                "open amount to pay: %(open_amount)s",
                **values,
            )
        return self.env._(
            "Advance payment of %(amount)s already invoiced "
            "(%(invoices)s) and credited by credit notes %(credit_notes)s; "
            "open amount to pay: %(open_amount)s",
            **values,
        )

    def _l10n_pt_ensure_advance_credit_note_pdfs(self, report):
        """Prepare the PDFs of the posted credit notes consuming advances."""
        self.ensure_one()
        for credit_note in self.l10n_pt_advance_payment_credit_note_ids.filtered(
            lambda credit_note: credit_note.state == "posted"
        ):
            credit_note._l10n_pt_ensure_credit_note_pdf(report)

    def _l10n_pt_ensure_credit_note_pdf(self, report):
        """Return this credit note PDF, fetching or rendering it if needed."""
        self.ensure_one()
        if attachment := self.invoice_pdf_report_id:
            return attachment
        uses_provider_pdf = hasattr(self, "_l10n_pt_uses_provider_pdf") and (
            self._l10n_pt_uses_provider_pdf()
        )
        if uses_provider_pdf:
            return self._l10n_pt_ensure_document_pdf()
        return self._l10n_pt_render_credit_note_pdf(report)

    def _l10n_pt_render_credit_note_pdf(self, report):
        """Render and store the standard credit note PDF."""
        self.ensure_one()
        report = report or self.env.ref("account.account_invoices")
        content, report_type = self.env["ir.actions.report"]._pre_render_qweb_pdf(
            report.report_name, self.ids
        )
        content_by_id = self.env["ir.actions.report"]._get_splitted_report(
            report.report_name, content, report_type
        )
        attachment = (
            self.env["ir.attachment"]
            .sudo()
            .create(
                {
                    "name": self._get_invoice_report_filename(report=report),
                    "raw": content_by_id[self.id],
                    "mimetype": "application/pdf",
                    "res_model": self._name,
                    "res_id": self.id,
                    "res_field": "invoice_pdf_report_file",
                }
            )
        )
        self.message_main_attachment_id = attachment
        self.invalidate_recordset(["invoice_pdf_report_id", "invoice_pdf_report_file"])
        return attachment

    def _create_downpayment_credit_notes(self):
        """Move applied down payments from the invoice to credit notes.

        The credit notes are created reversing the advance invoices, or
        re-attached when they already exist: deleting a draft final
        invoice orphans them, and Odoo does not regenerate the deduction
        lines when invoicing the order again.
        """
        self.ensure_one()
        downpayment_lines = self.invoice_line_ids.filtered(
            lambda line: line.is_downpayment and line.price_subtotal < 0
        )
        # The advance invoices are the posted invoices of the order down
        # payment lines; deduction lines have negative quantities and the
        # credit notes reversing them are refunds, so neither qualifies.
        downpayment_invoices = (
            self.line_ids.sale_line_ids.order_id.order_line.filtered(
                lambda line: line.is_downpayment and not line.display_type
            )
            .invoice_lines.filtered(lambda line: line.quantity > 0)
            .move_id.filtered(
                lambda move: (
                    move.move_type == "out_invoice"
                    and move.state == "posted"
                    and move not in self
                )
            )
        )
        if not downpayment_invoices:
            return
        credit_notes = self.env["account.move"]
        to_reverse = self.env["account.move"]
        for dp_invoice in downpayment_invoices:
            # Reuse an existing credit note rather than crediting the
            # advance twice: a deleted draft final invoice drops its link
            # here but leaves the reversal behind.
            existing = dp_invoice.reversal_move_ids.filtered(
                lambda move: move.state != "cancel"
            )
            if existing:
                conflicts = existing.filtered(
                    lambda move: (
                        move.l10n_pt_advance_payment_invoice_id
                        and move.l10n_pt_advance_payment_invoice_id != self
                    )
                )
                if conflicts:
                    raise UserError(
                        self.env._(
                            "Advance payment credit notes %(credit_notes)s are "
                            "already linked to invoices %(invoices)s. Cancel those "
                            "invoices and credit notes before invoicing the sales "
                            "order again.",
                            credit_notes=format_list(
                                self.env, conflicts.mapped("name")
                            ),
                            invoices=format_list(
                                self.env,
                                conflicts.l10n_pt_advance_payment_invoice_id.mapped(
                                    "name"
                                ),
                            ),
                        )
                    )
                credit_notes |= existing
            else:
                to_reverse |= dp_invoice
        credit_notes |= to_reverse._reverse_moves(
            [
                {"ref": self.env._("Reversal of: %s", dp_invoice.name)}
                for dp_invoice in to_reverse
            ]
        )
        # Re-attaching never steals a credit note already consumed by
        # another invoice.
        credit_notes.filtered(
            lambda move: not move.l10n_pt_advance_payment_invoice_id
        ).l10n_pt_advance_payment_invoice_id = self.id
        if not downpayment_lines:
            return
        downpayment_lines.unlink()

    def _reconcile_advance_payment(self):
        """Apply the advance credit note to the invoice consuming the advance.

        Core ``_post`` first reconciles reversal moves with their reversed
        entries. That is not the advance payment flow: the advance invoice
        remains the customer's debt for the advance, paid or not, while its
        credit note is the advance deduction applied to the final invoice.
        Undo only that reversal reconciliation; payments already made on
        the advance invoice are preserved. Then apply the credit to the
        invoice consuming the advance. Odoo 20 reconciles draft journal
        items, so the credit applies even while that invoice is a draft.
        Reconciled lines are skipped, so running it again is a no-op.
        """
        self.ensure_one()
        invoice = self.l10n_pt_advance_payment_invoice_id
        if not invoice or invoice.state == "cancel":
            return
        self._l10n_pt_unreconcile_reversed_entry()
        lines = (self.line_ids | invoice.line_ids).filtered(
            lambda line: (
                line.account_id.account_type == "asset_receivable"
                and not line.reconciled
            )
        )
        for group_lines in lines.grouped(
            lambda line: (line.account_id, line.currency_id)
        ).values():
            group_lines.reconcile()

    def _l10n_pt_unreconcile_reversed_entry(self):
        """Detach only the automatic reconciliation with the reversed invoice."""
        self.ensure_one()
        reversed_move = self.reversed_entry_id
        if not reversed_move:
            return
        receivable_lines = self.line_ids.filtered(
            lambda line: line.account_id.account_type == "asset_receivable"
        )
        partials = (
            receivable_lines.matched_debit_ids | receivable_lines.matched_credit_ids
        )
        partials.filtered(
            lambda partial: (
                partial.debit_move_id.move_id == reversed_move
                or partial.credit_move_id.move_id == reversed_move
            )
        ).unlink()

    def _l10n_pt_credit_notes_with_active_invoices(self):
        """Return linked credit notes whose consuming invoices are active."""
        return self.filtered(
            lambda move: (
                move.l10n_pt_advance_payment_invoice_id
                and move.l10n_pt_advance_payment_invoice_id.state != "cancel"
            )
        )

    def _get_l10n_pt_advance_payment_credit_notes(self):
        return self.l10n_pt_advance_payment_credit_note_ids.filtered(
            lambda move: move.state == "draft"
        )
