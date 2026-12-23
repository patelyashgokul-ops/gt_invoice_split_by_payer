from decimal import Decimal

from odoo import _, api, fields, models, Command
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain

from ..models.account_move import GROUP
from ..services.allocation_engine import units, number
from ..services.invoice_preview import preview, partner_check


def authorized(env):
    return env.user.has_group(GROUP) and env.user.has_group('account.group_account_invoice')


class AccountMove(models.Model):
    _inherit = 'account.move'

    gt_can_split = fields.Boolean(compute='_compute_can_split', groups=GROUP)

    @api.depends_context('uid', 'company')
    @api.depends('state', 'partner_id', 'amount_total', 'line_ids')
    def _compute_can_split(self):
        for move in self:
            move.gt_can_split = False
            if move._origin and authorized(self.env) and move.state == 'draft' and move.move_type == 'out_invoice':
                try:
                    move._origin._gt_check_source(move.company_id)
                except (AccessError, ValidationError):
                    continue
                move.gt_can_split = True

    def action_gt_split(self):
        self.ensure_one()
        if not authorized(self.env):
            raise AccessError(_("Both billing and invoice split permissions are required."))
        self._gt_check_source(self.company_id)
        return self.env['gt.invoice.split.wizard'].create({'source_move_id': self.id})._open()


class Guard(models.AbstractModel):
    _name = 'gt.preview.guard'
    _description = 'Preview input restrictions'
    _allow_sudo_commands = False

    @api.model
    def _access_domain(self, operation):
        if not authorized(self.env):
            return Domain.FALSE
        move = self.env['account.move']
        domain = Domain('source_move_id', 'any', move._access_domain('read') & move._access_domain('write'))
        domain &= Domain('create_uid', '=', self.env.uid)
        if self._name.endswith('.line'):
            domain = Domain('wizard_id', 'any', domain)
        return super()._access_domain(operation) & domain

    def _add_missing_default_values(self, values):
        vals = super()._add_missing_default_values(values)
        if vals.keys() - self._allowed - {self._parent_field}:
            raise AccessError(_("Only allocation inputs can be supplied."))
        self._check_values(vals)
        return vals

    def write(self, vals):
        self.check_access('write')
        if vals.keys() - self._allowed:
            raise AccessError(_("Source, preview and validation fields are protected."))
        self._check_values(vals)
        if vals.keys() - {'billing_responsibility_confirmed'}:
            self._parents()._invalidate_preview()
        return super().write(vals)


class Wizard(models.TransientModel):
    _name = 'gt.invoice.split.wizard'
    _inherit = 'gt.preview.guard'
    _description = 'Split by Payer'
    _parent_field = 'source_move_id'
    _allowed = {'allocation_mode', 'payer_line_ids', 'billing_responsibility_confirmed'}

    source_move_id = fields.Many2one('account.move', required=True, readonly=True, ondelete='cascade')
    company_id = fields.Many2one(related='source_move_id.company_id', compute_sudo=False)
    currency_id = fields.Many2one(related='source_move_id.currency_id', compute_sudo=False)
    source_partner_id = fields.Many2one(related='source_move_id.partner_id', compute_sudo=False)
    allocation_mode = fields.Selection([('percentage', 'Percentage'), ('fixed', 'Fixed amount')],
                                       default='percentage', required=True)
    payer_line_ids = fields.One2many('gt.invoice.split.wizard.line', 'wizard_id')
    billing_responsibility_confirmed = fields.Boolean()
    preview_state = fields.Selection([('not_calculated', 'Not calculated'), ('valid', 'Valid'),
                                     ('invalid', 'Invalid'), ('stale', 'Recalculate')], readonly=True)
    validation_message = fields.Text(readonly=True)
    preview_fingerprint = fields.Char(readonly=True)
    split_id = fields.Many2one('gt.invoice.split', readonly=True)
    source_net = fields.Monetary(related='source_move_id.amount_untaxed', compute_sudo=False)
    source_tax = fields.Monetary(related='source_move_id.amount_tax', compute_sudo=False)
    source_gross = fields.Monetary(related='source_move_id.amount_total', compute_sudo=False)
    proposed_net = fields.Monetary(readonly=True)
    proposed_tax = fields.Monetary(readonly=True)
    proposed_gross = fields.Monetary(readonly=True)
    delta_net = fields.Monetary(readonly=True)
    delta_tax = fields.Monetary(readonly=True)
    delta_gross = fields.Monetary(readonly=True)
    details = fields.Text(readonly=True)

    def _parents(self):
        return self

    def _check_values(self, vals):
        if 'source_move_id' in vals:
            move = self.env['account.move'].browse(vals['source_move_id'])
            move._gt_check_source(move.company_id)

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        super(Guard, records).write({'preview_state': 'not_calculated'})
        return records

    def _invalidate_preview(self):
        self.check_access('write')
        self.lock_for_update()
        if self.split_id:
            raise AccessError(_("Open a new wizard to revise a validated split."))
        for wizard in self.filtered(lambda r: r.preview_state in ('valid', 'invalid')):
            super(Guard, wizard).write(dict(preview_state='stale', preview_fingerprint=False,
                validation_message=_("Allocation changed. Calculate again."), billing_responsibility_confirmed=False))

    @api.onchange('allocation_mode')
    def _clear_mode(self):
        for line in self.payer_line_ids:
            line.percentage = line.requested_amount = 0

    @api.onchange('allocation_mode', 'payer_line_ids')
    def _changed(self):
        if self.preview_state in ('valid', 'invalid'):
            self.preview_state = 'stale'
            self.billing_responsibility_confirmed = False
            self.validation_message = _("Allocation changed. Calculate again.")

    def _open(self):
        return dict(type='ir.actions.act_window', res_model=self._name, res_id=self.id,
                    name=_("Split by Payer"), views=[(False, 'form')], target='new',
                    context={'dialog_size': 'extra-large'})

    def _calculate(self):
        self.ensure_one()
        self.check_access('write')
        self.lock_for_update()
        if self.split_id:
            raise AccessError(_("This validation is complete."))
        if self.company_id not in self.env.companies or not authorized(self.env):
            raise AccessError(_("Select an authorized billing company."))
        clean = self.with_context({}, allowed_company_ids=self.env.companies.ids).with_company(self.company_id)
        clean.payer_line_ids.check_access('read')
        return preview(clean.source_move_id, clean.allocation_mode, clean.payer_line_ids)

    def action_preview(self):
        try:
            data = self._calculate()
        except ValidationError as error:
            super(Guard, self).write(dict(preview_state='invalid', validation_message=str(error),
                                          preview_fingerprint=False, billing_responsibility_confirmed=False))
            return self._open()
        check = data['reconciliation']
        details = []
        for line, row in zip(self.payer_line_ids, data['proposals'], strict=True):
            net, tax, gross = row['totals']
            super(Guard, line).write(dict(net=net, tax=tax, gross=gross, target=row['target'],
                                         difference=row['difference'], status='Review' if row['difference'] else 'Matched'))
            for charge in row['lines']:
                v = charge['values']
                details.append(f"{line.partner_id.display_name} · {v['name']} · {v['quantity']} × {v['price_unit']}"
                               f" · {v['discount']}% discount · {charge['net']} net")
        net, tax, gross = check['totals']
        dn, dt, dg = check['differences']
        super(Guard, self).write(dict(preview_state='valid' if check['valid'] else 'invalid',
            preview_fingerprint=data['fingerprint'], validation_message=' '.join(map(str, data['errors'])),
            proposed_net=net, proposed_tax=tax, proposed_gross=gross, details='\n'.join(details),
            delta_net=dn, delta_tax=dt, delta_gross=dg, billing_responsibility_confirmed=False))
        return self._open()

    def action_validate(self):
        self.ensure_one()
        self.check_access('write')
        if self.preview_state != 'valid' or not self.billing_responsibility_confirmed:
            raise ValidationError(_("Calculate a valid preview and confirm billing responsibility."))
        try:
            data = self._calculate()
        except ValidationError as error:
            return self._stale(str(error))
        if data['errors'] or data['fingerprint'] != self.preview_fingerprint:
            return self._stale(_("Invoice or accounting settings changed."))
        with self.env.cr.savepoint():
            split = self.env['gt.invoice.split'].with_context({}, allowed_company_ids=self.env.companies.ids).with_company(
                self.company_id).create(dict(source_move_id=self.source_move_id.id, company_id=self.company_id.id,
                    allocation_mode=self.allocation_mode, payer_ids=[Command.create({k: v[k] for k in Line._allowed}) for v in data['inputs']]))
            split._seal(data)
            super(Guard, self).write({'split_id': split.id})
        return self._open()

    def _stale(self, reason):
        super(Guard, self).write(dict(preview_state='stale', validation_message=reason + _(" Calculate again."),
                                     preview_fingerprint=False, billing_responsibility_confirmed=False))
        return self._open()



    payer_count = fields.Integer(compute='_count_payers')

    @api.depends('payer_line_ids')
    def _count_payers(self):
        for wizard in self:
            wizard.payer_count = len(wizard.payer_line_ids)


    def action_generate(self):
        self.ensure_one()
        self.check_access('write')
        if not authorized(self.env) or self.create_uid != self.env.user or self.company_id not in self.env.companies:
            raise AccessError(_("Use your own validated split in an authorized company."))
        clean = self.with_context({}, allowed_company_ids=self.env.companies.ids,
                                  tracking_disable=True).with_company(self.company_id)
        with self.env.cr.savepoint():
            clean.lock_for_update()
            clean.invalidate_recordset()
            if not clean.split_id or clean.preview_state != 'valid' or not clean.billing_responsibility_confirmed:
                raise ValidationError(_("Validate the split and confirm payer responsibility first."))
            clean.split_id._generate(clean)
            return clean.source_move_id.action_gt_details()

class Line(models.TransientModel):
    _name = 'gt.invoice.split.wizard.line'
    _inherit = 'gt.preview.guard'
    _description = 'Proposed payer'
    _order = 'sequence, id'
    _parent_field = 'wizard_id'
    _allowed = {'partner_id', 'sequence', 'percentage', 'requested_amount', 'is_remainder'}

    wizard_id = fields.Many2one('gt.invoice.split.wizard', required=True, ondelete='cascade')
    currency_id = fields.Many2one(related='wizard_id.currency_id', compute_sudo=False)
    partner_id = fields.Many2one('res.partner', required=True)
    sequence = fields.Integer(default=10)
    percentage = fields.Float(digits=(7, 4))
    requested_amount = fields.Monetary()
    is_remainder = fields.Boolean()
    net = fields.Monetary(readonly=True)
    tax = fields.Monetary(readonly=True)
    gross = fields.Monetary(readonly=True)
    target = fields.Monetary(readonly=True)
    difference = fields.Monetary(readonly=True)
    status = fields.Char(readonly=True)

    @api.onchange('is_remainder')
    def _clear_share(self):
        if self.is_remainder:
            self.percentage = self.requested_amount = 0

    def _parents(self):
        return self.wizard_id

    def _check_values(self, vals):
        parents = self.env['gt.invoice.split.wizard'].browse(vals['wizard_id']) if 'wizard_id' in vals else self.wizard_id
        parents.check_access('write')
        for wizard in parents:
            if 'partner_id' in vals:
                partner_check(self.env['res.partner'].browse(vals['partner_id']), wizard.company_id)
            if 'percentage' in vals:
                units(vals['percentage'], Decimal('0.0001'))
            if 'requested_amount' in vals:
                units(vals['requested_amount'], number(wizard.currency_id.rounding))
        if 'wizard_id' in vals:
            parents._invalidate_preview()

    @api.ondelete(at_uninstall=False)
    def _on_remove(self):
        # Parent deletion is handled by the foreign key. Direct line deletion
        # must invalidate the owning wizard as well.
        self.wizard_id._invalidate_preview()



