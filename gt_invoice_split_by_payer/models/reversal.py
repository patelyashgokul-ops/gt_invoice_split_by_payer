from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from ..services.invoice_preview import preview
from .generation import require
from .invoice_split import SplitAccess

MANAGER = 'gt_invoice_split_by_payer.group_split_manager'


class Split(models.Model):
    _inherit = 'gt.invoice.split'

    def _authorize_reversal(self):
        self.ensure_one()
        if not (self.env.user.has_group(MANAGER)
                and self.env.user.has_group('account.group_account_invoice')):
            raise AccessError(_("A split manager with billing access is required."))
        self.check_access('write')
        if self.company_id not in self.env.companies:
            raise AccessError(_("Select the split company."))

    def action_reverse_split(self):
        self._authorize_reversal()
        return dict(type='ir.actions.act_window', name=_("Reverse Invoice Split"),
                    res_model='gt.invoice.split.reverse.wizard', views=[(False, 'form')],
                    target='new', context=dict(default_split_id=self.id))

    def _check_reversal(self):
        self._authorize_reversal()
        snapshot = self.generation_snapshot or {}
        if self.state != 'generated':
            raise ValidationError(_("Only an active generated split can be reversed."))
        if snapshot.get('version') != 4:
            raise ValidationError(_("Draft issuance history is unknown. Reversal is blocked."))
        source = self.source_move_id
        children = self.payer_ids.generated_move_id
        require(source.exists() and source.gt_revision == self.source_revision
                and len(children.exists()) == len(self.payer_ids) == len(snapshot['invoices']) >= 2)
        batch = source | children
        batch.check_access('read')
        batch.check_access('write')
        batch.line_ids.check_access('read')
        batch.line_ids.check_access('write')
        require(batch.company_id == self.company_id and source.journal_id.active
                and source.state == 'cancel' and source.gt_role == 'source')
        source._check_draftable()
        if source._get_violated_lock_dates(source.date, bool(source.amount_tax)):
            raise ValidationError(_("The original accounting date is locked."))
        for move in batch:
            if move.posted_before or move.state == 'posted':
                raise ValidationError(_("%s has been posted. Use a standard accounting correction.", move.display_name))
            if (move.payment_state != 'not_paid' or move.payment_ids or move.matched_payment_ids
                    or move.line_ids.matched_debit_ids or move.line_ids.matched_credit_ids
                    or move.line_ids.full_reconcile_id or move.reversal_move_ids):
                raise ValidationError(_("Payment, reconciliation or credit activity prevents reversal."))
            if move.is_move_sent or move.access_token or move.sending_data or move.invoice_pdf_report_id:
                raise ValidationError(_("Delivery or sharing evidence prevents reversal."))
            move._gt_check_provenance()
        for payer in self.payer_ids:
            child = payer.generated_move_id
            require(child.gt_role == 'payer' and child.state == 'draft')
            self._verify_child(child, payer)
        require(len(self.allocation_ids) == sum(len(row['charges']) for row in snapshot['invoices']))

    def _reverse_batch(self, wizard):
        self._authorize_reversal()
        source = self.source_move_id
        source.check_access('write')
        source.lock_for_update()
        self.lock_for_update()
        self.invalidate_recordset()
        if self.state == 'reversed':
            return self._get_records_action(context={'allowed_company_ids': self.env.companies.ids})
        children = self.payer_ids.generated_move_id.sorted('id')
        children.check_access('write')
        children.lock_for_update()
        batch = source | children
        batch.invalidate_recordset()
        batch.line_ids.lock_for_update()
        batch.line_ids.invalidate_recordset()
        self._check_reversal()
        reason = (wizard.reversal_reason or '').strip()
        if not (reason and wizard.confirm_full_batch and wizard.confirm_no_external_issuance):
            raise ValidationError(_("Enter a reason and confirm both statements."))
        for child in children:
            child._gt_mark(False)
            child.button_cancel()
            child._gt_mark('reversed')
        require(all(c.state == 'cancel' and c.gt_role == 'reversed' for c in children))
        source._gt_restore()
        require(source.state == 'draft' and not source.gt_role
                and source._gt_snapshot()[1] == self.source_fingerprint
                and source.currency_id.is_zero(sum(source.line_ids.mapped('balance'))))
        super(SplitAccess, self).write(dict(state='reversed', reversed_by_id=self.env.uid,
                                           reversed_at=fields.Datetime.now(), reversal_reason=reason))
        restored = preview(source, self.allocation_mode, self.payer_ids)
        require(not restored['errors'] and restored['fingerprint'] == self.validation_fingerprint)
        return source._get_records_action(context={'allowed_company_ids': self.env.companies.ids})


class Reverse(models.TransientModel):
    _name = 'gt.invoice.split.reverse.wizard'
    _description = 'Reverse Invoice Split'

    split_id = fields.Many2one('gt.invoice.split', required=True, readonly=True)
    source_move_id = fields.Many2one(related='split_id.source_move_id', compute_sudo=False)
    currency_id = fields.Many2one(related='split_id.currency_id', compute_sudo=False)
    payer_invoice_count = fields.Integer(related='split_id.generated_count', compute_sudo=False)
    original_amount_total = fields.Monetary(related='split_id.original_total', compute_sudo=False)
    generated_amount_total = fields.Monetary(related='split_id.actual_gross', compute_sudo=False)
    blocking_message = fields.Text(compute='_eligibility')
    reversal_reason = fields.Text()
    confirm_full_batch = fields.Boolean()
    confirm_no_external_issuance = fields.Boolean()

    @api.depends('split_id')
    def _eligibility(self):
        for wizard in self:
            try:
                wizard.split_id.with_company(wizard.split_id.company_id)._check_reversal()
                wizard.blocking_message = False
            except UserError as error:
                wizard.blocking_message = str(error)

    def write(self, vals):
        if vals.keys() - {'reversal_reason', 'confirm_full_batch', 'confirm_no_external_issuance'}:
            raise AccessError(_("Reopen the wizard to change splits."))
        return super().write(vals)

    def action_confirm(self):
        self.ensure_one()
        self.check_access('write')
        if self.create_uid != self.env.user:
            raise AccessError(_("Open your own reversal wizard."))
        clean = self.with_context({}, allowed_company_ids=self.env.companies.ids, tracking_disable=True)
        with self.env.cr.savepoint():
            clean.lock_for_update()
            clean.invalidate_recordset()
            split = clean.split_id
            split._authorize_reversal()
            return split.with_company(split.company_id)._reverse_batch(clean)

