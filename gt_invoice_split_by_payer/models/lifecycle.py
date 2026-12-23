"""Protect split accounting records independently of the caller's split visibility."""
from contextvars import ContextVar

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .account_move import GROUP

_posting = ContextVar('gt_split_posting', default=frozenset())


def blocked(self):
    raise ValidationError(self.env._("This invoice is protected by a completed payer split."))


class Move(models.Model):
    _inherit = 'account.move'

    gt_role = fields.Selection([('source', 'Consumed original'), ('payer', 'Payer invoice'), ('reversed', 'Cancelled payer')],
                               readonly=True, copy=False)
    gt_navigation = fields.Selection([('source', 'Original'), ('payer', 'Payer'), ('reversed', 'Reversed')],
                                     compute='_gt_navigation', groups=GROUP)

    def _add_missing_default_values(self, values):
        vals = super()._add_missing_default_values(values)
        if {'gt_role', 'gt_revision'} & vals.keys():
            raise AccessError(_("Split status is protected."))
        if vals.get('reversed_entry_id'):
            self.browse(vals['reversed_entry_id'])._gt_require_posted()
        return vals

    gt_revision = fields.Integer(readonly=True, copy=False)

    def _gt_restore(self):
        super().write(dict(gt_role=False, gt_revision=self.gt_revision + 1))
        self.button_draft()

    def _gt_mark(self, role):
        super().write({'gt_role': role})

    def write(self, vals):
        if {'gt_role', 'gt_revision'} & vals.keys():
            raise AccessError(_("Split status is protected."))
        if vals.keys() & {'access_token', 'sending_data', 'is_move_sent', 'invoice_pdf_report_file',
                          'matched_payment_ids', 'payment_state', 'ubl_cii_xml_file'}:
            self._gt_require_posted()
        if vals.get('reversed_entry_id'):
            self.browse(vals['reversed_entry_id'])._gt_require_posted()
        if vals.keys() & {'state', 'company_id', 'currency_id', 'partner_id', 'partner_shipping_id',
                          'invoice_payment_term_id', 'invoice_date', 'invoice_date_due', 'date',
                          'fiscal_position_id', 'journal_id', 'invoice_line_ids', 'line_ids', 'move_type',
                          'tax_totals', 'invoice_cash_rounding_id', 'auto_post', 'posted_before',
                          'invoice_currency_rate', 'document_tax_mode', 'amount_total', 'amount_tax',
                          'amount_untaxed', 'name', 'commercial_partner_id', 'is_storno'}:
            for move in self:
                if move.gt_role and move.id not in _posting.get():
                    blocked(self)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _gt_no_delete(self):
        if any(self.mapped('gt_role')):
            blocked(self)

    def button_draft(self):
        if any(self.mapped('gt_role')):
            blocked(self)
        return super().button_draft()

    def button_cancel(self):
        if any(self.mapped('gt_role')):
            blocked(self)
        return super().button_cancel()

    def copy_data(self, default=None):
        if {'source', 'reversed'} & set(self.mapped('gt_role')):
            blocked(self)
        return super().copy_data(default)

    def _post(self, soft=True):
        if {'source', 'reversed'} & set(self.mapped('gt_role')):
            blocked(self)
        children = self.filtered('gt_role')
        if not children:
            return super()._post(soft=soft)
        children.check_access('write')
        children.lock_for_update()
        children.invalidate_recordset()
        children.line_ids.lock_for_update()
        for child in children:
            if child.company_id not in self.env.companies:
                raise AccessError(_("Select the invoice company."))
            # No hidden source data is returned to the posting user.
            internal = child.with_context({}, allowed_company_ids=child.company_id.ids).sudo()
            payer = internal.gt_split_payer_ids
            if len(payer) != 1:
                blocked(self)
            payer.split_id._verify_child(internal, payer)
        token = _posting.set(frozenset(children.ids))
        try:
            return super()._post(soft=soft)
        finally:
            _posting.reset(token)

    def _gt_visible_split(self):
        self.ensure_one()
        self.check_access('read')
        if not self.env.user.has_group(GROUP) or not self.env.user.has_group('account.group_account_invoice'):
            raise AccessError(_("Billing and split access are required."))
        split = self.env['gt.invoice.split'].search([
            ('state', '=', 'reversed' if self.gt_role == 'reversed' else 'generated'),
            ('source_move_id' if self.gt_role == 'source' else 'payer_ids.generated_move_id', '=', self.id)])
        if len(split) != 1:
            raise AccessError(_("No accessible completed split."))
        split.source_move_id.check_access('read')
        split.payer_ids.partner_id.check_access('read')
        split.payer_ids.generated_move_id.check_access('read')
        return split

    @api.depends_context('uid', 'company')
    @api.depends('gt_role')
    def _gt_navigation(self):
        for move in self:
            move.gt_navigation = False
            if move.gt_role and move._origin:
                try:
                    move._origin._gt_visible_split()
                except AccessError:
                    continue
                move.gt_navigation = move.gt_role

    def action_gt_children(self):
        children = self._gt_visible_split().payer_ids.generated_move_id
        return dict(type='ir.actions.act_window', name=_("Split Invoices"), res_model='account.move',
                    views=[(self.env.ref('gt_invoice_split_by_payer.payer_list').id, 'list'), (False, 'form')],
                    domain=[('id', 'in', children.ids)], context={'create': False})

    def action_gt_original(self):
        return self._gt_visible_split().source_move_id._get_records_action()

    def action_gt_details(self):
        return self._gt_visible_split()._get_records_action()


class Line(models.Model):
    _inherit = 'account.move.line'

    def _gt_guard(self, moves):
        for move in moves:
            if move.gt_role and move.id not in _posting.get():
                blocked(self)
        drafts = moves.filtered(lambda m: m.move_type == 'out_invoice' and m.state == 'draft' and not m.gt_role)
        if drafts:
            drafts.check_access('write')
            drafts.lock_for_update()
            # Advance the parent tuple version even for an independent insert.
            # A repeatable-read generator with an older snapshot must abort.
            self.env.cr.execute("UPDATE account_move SET write_date = write_date WHERE id IN %s",
                                [tuple(drafts.ids)])

    @api.model_create_multi
    def create(self, vals_list):
        ids = {v.get('move_id') or self.env.context.get('default_move_id') for v in vals_list}
        self._gt_guard(self.env['account.move'].browse(sorted(ids - {None, False})))
        return super().create(vals_list)

    def write(self, vals):
        if vals.keys() - {'matching_number', 'full_reconcile_id', 'reconciled', 'amount_residual',
                          'amount_residual_currency', 'payment_id', 'parent_state', 'move_name',
                          'analytic_line_ids', 'epd_dirty', 'discount_allocation_dirty'}:
            self._gt_guard(self.move_id | self.env['account.move'].browse(vals.get('move_id')))
        return super().write(vals)

    def unlink(self):
        self._gt_guard(self.move_id)
        return super().unlink()


