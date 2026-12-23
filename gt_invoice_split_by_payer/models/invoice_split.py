from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain

from ..services.allocation_engine import Share, allocate


_EVIDENCE = object()


class SplitAccess(models.AbstractModel):
    _name = 'gt.split.access'
    _description = 'Invoice split authorization'
    _check_company_auto = True
    _allow_sudo_commands = False
    _editable = frozenset()
    _initial = frozenset()

    @api.model
    def _access_domain(self, operation):
        if not self.env.user.has_group('account.group_account_invoice'):
            return Domain.FALSE
        domain = super()._access_domain(operation)
        move = self.env['account.move']
        source = move._access_domain('read')
        if operation != 'read':
            source &= move._access_domain('write')
        guard = Domain('source_move_id', 'any', source)
        # The snapshot includes all payers. Reject the entire record if even
        # one of those identities or child invoices is hidden by record rules.
        hidden = Domain('partner_id', 'any!', ~self.env['res.partner']._access_domain('read'))
        hidden |= Domain('generated_move_id', 'any!', ~move._access_domain('read'))
        guard &= ~Domain('customer_id', 'any!', ~self.env['res.partner']._access_domain('read'))
        guard &= Domain('payer_ids', 'not any!', hidden)
        if self._name != 'gt.invoice.split':
            guard = Domain('split_id', 'any', guard)
        return domain & guard

    def _add_missing_default_values(self, values):
        vals = super()._add_missing_default_values(values)
        if (self._name == 'gt.invoice.split.allocation' and self.env.su
                and self.env.context.get('_gt_evidence') is _EVIDENCE):
            return vals
        if vals.keys() - self._initial - self._editable:
            raise AccessError(_("Only draft configuration fields may be supplied."))
        self._check_inputs(vals)
        return vals

    def _check_inputs(self, vals):
        if not self._initial:
            raise AccessError(_("Allocation evidence is read-only."))

    def _draft_parents(self):
        return self if self._name == 'gt.invoice.split' else self.split_id

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access('create')
        if self._name == 'gt.invoice.split.payer':
            parents = {v.get('split_id') or self.env.context.get('default_split_id') for v in vals_list}
            self.env['gt.invoice.split'].browse(sorted(parents - {None, False}))._require_draft()
        records = super().create(vals_list)
        records._draft_parents()._check_configuration()
        return records

    def write(self, vals):
        self.check_access('write')
        if vals.keys() - self._editable:
            raise AccessError(_("Workflow, ownership and evidence fields are protected."))
        self._check_inputs(vals)
        parents = self._draft_parents()
        parents._require_draft()
        result = super().write(vals)
        parents._check_configuration()
        return result

    @api.ondelete(at_uninstall=False)
    def _protect_history(self):
        self._draft_parents()._require_draft()


class InvoiceSplit(models.Model):
    _name = 'gt.invoice.split'
    _inherit = 'gt.split.access'
    _description = 'Invoice Split by Payer'
    _rec_name = 'source_move_id'
    _initial = {'source_move_id', 'company_id', 'state'}
    _editable = {'allocation_mode', 'payer_ids'}

    company_id = fields.Many2one('res.company', required=True, index=True,
                                 default=lambda self: self.env.company, ondelete='restrict')
    currency_id = fields.Many2one(related='company_id.currency_id')
    source_move_id = fields.Many2one('account.move', required=True, index=True,
                                     check_company=True, ondelete='restrict', copy=False)
    allocation_mode = fields.Selection([('percentage', 'Percentage'), ('fixed', 'Fixed gross')],
                                       required=True, default='percentage')
    state = fields.Selection([
        ('draft', 'Draft'), ('validated', 'Validated'),
        ('generated', 'Generated'), ('reversed', 'Reversed'),
    ], required=True, readonly=True, default='draft', copy=False)
    payer_ids = fields.One2many('gt.invoice.split.payer', 'split_id', copy=False)
    allocation_ids = fields.One2many('gt.invoice.split.allocation', 'split_id', readonly=True, copy=False)
    source_snapshot = fields.Json(readonly=True, copy=False)
    source_fingerprint = fields.Char(readonly=True, copy=False)
    validated_by_id = fields.Many2one('res.users', readonly=True, copy=False)
    validated_at = fields.Datetime(readonly=True, copy=False)
    generated_by_id = fields.Many2one('res.users', readonly=True, copy=False)
    generated_at = fields.Datetime(readonly=True, copy=False)
    reversed_by_id = fields.Many2one('res.users', readonly=True, copy=False)
    reversed_at = fields.Datetime(readonly=True, copy=False)
    reversal_reason = fields.Text(readonly=True, copy=False)

    def _check_inputs(self, vals):
        if vals.get('state', 'draft') != 'draft':
            raise AccessError(_("Splits must start in draft."))
        if vals.get('allocation_mode', 'percentage') not in ('percentage', 'fixed'):
            raise ValidationError(_("Choose percentage or fixed gross allocation."))
        if 'source_move_id' in vals:
            self.env['account.move'].browse(vals['source_move_id']).check_access('write')

    def _require_draft(self):
        self.check_access('write')
        self.lock_for_update()
        for split in self:
            if split.state != 'draft' or split.allocation_ids:
                raise AccessError(_("Only drafts without evidence can be changed."))

    def _check_configuration(self):
        self._require_draft()
        for split in self:
            split.source_move_id._gt_check_source(split.company_id)
            payers = split.payer_ids
            if len(payers) > 50 or len(payers.filtered('is_remainder')) > 1:
                raise ValidationError(_("Use at most 50 payers and one remainder payer."))
            for payer in payers:
                payer._check_payer()
            if len(payers.partner_id.commercial_partner_id) != len(payers):
                raise ValidationError(_("Choose distinct commercial billing identities."))

    def calculate_targets(self):
        """Return decimal strings keyed by persistent IDs. No workflow change."""
        self.ensure_one()
        self._check_configuration()
        move = self.source_move_id
        lines = move.line_ids.filtered(lambda line: line.display_type == 'product').sorted('id')
        payers = self.payer_ids.sorted(lambda p: (p.sequence, p.id))
        plan = allocate(self.allocation_mode, move.amount_total, lines.mapped('price_subtotal'),
                        [Share(p.percentage, p.requested_amount, p.is_remainder) for p in payers],
                        self.currency_id.rounding)
        return {
            'payer_ids': payers.ids, 'line_ids': lines.ids,
            'gross_targets': list(map(str, plan.gross_targets)),
            'preliminary_net': list(map(str, plan.preliminary_net)),
            'net_rows': [list(map(str, row)) for row in plan.net_rows],
        }

    validation_snapshot = fields.Json(readonly=True, copy=False)
    validation_fingerprint = fields.Char(readonly=True, copy=False)

    source_revision = fields.Integer(readonly=True, copy=False)

    def _seal(self, result):
        self.ensure_one()
        self._require_draft()
        if not result['reconciliation']['valid'] or result['errors']:
            raise ValidationError(_("Recalculate a valid preview."))
        super(SplitAccess, self).write({
            'state': 'validated', 'source_revision': self.source_move_id.gt_revision, 'source_snapshot': result['source'],
            'source_fingerprint': result['source_fingerprint'], 'validation_snapshot': result,
            'validation_fingerprint': result['fingerprint'], 'validated_by_id': self.env.uid,
            'validated_at': fields.Datetime.now(),
        })

