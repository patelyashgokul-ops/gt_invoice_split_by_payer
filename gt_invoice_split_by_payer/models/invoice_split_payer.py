from decimal import Decimal

from odoo import _, fields, models
from odoo.exceptions import ValidationError

from ..services.allocation_engine import number, units


class InvoiceSplitPayer(models.Model):
    _name = 'gt.invoice.split.payer'
    _inherit = 'gt.split.access'
    _description = 'Invoice Split Payer'
    _order = 'sequence, id'
    _rec_name = 'partner_id'
    _initial = {'split_id'}
    _editable = {'partner_id', 'sequence', 'percentage', 'requested_amount', 'is_remainder'}

    split_id = fields.Many2one('gt.invoice.split', required=True, index=True,
                               ondelete='cascade', check_company=True, copy=False)
    company_id = fields.Many2one(related='split_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='split_id.currency_id')
    sequence = fields.Integer(default=10)
    partner_id = fields.Many2one('res.partner', required=True, check_company=True, ondelete='restrict')
    percentage = fields.Float(digits=(7, 4))
    requested_amount = fields.Monetary()
    is_remainder = fields.Boolean()
    generated_move_id = fields.Many2one('account.move', readonly=True, copy=False, index=True,
                                        ondelete='restrict', check_company=True)
    _unique_generated = models.Constraint('UNIQUE(generated_move_id)', 'Invoice already assigned.')

    def _check_inputs(self, vals):
        if 'partner_id' in vals:
            self.env['res.partner'].browse(vals['partner_id']).check_access('read')
        if 'percentage' in vals:
            units(vals['percentage'], Decimal('0.0001'))
        if 'requested_amount' in vals:
            parents = self.env['gt.invoice.split'].browse(vals['split_id']) if 'split_id' in vals else self.split_id
            for parent in parents:
                parent.check_access('write')
                units(vals['requested_amount'], number(parent.currency_id.rounding))

    def _check_payer(self):
        partner = self.partner_id
        partner.check_access('read')
        commercial = partner.commercial_partner_id
        commercial.check_access('read')
        if any(not p.active or (p.company_id and p.company_id != self.company_id)
               for p in partner | commercial):
            raise ValidationError(_("Choose an active payer compatible with this company."))
        value, other = number(self.percentage), number(self.requested_amount)
        if self.split_id.allocation_mode == 'fixed':
            value, other = other, value
        if other or (value != 0 if self.is_remainder else value <= 0):
            raise ValidationError(_("Enter only the selected positive share or leave a remainder blank."))
        if self.percentage > 100:
            raise ValidationError(_("Percentage cannot exceed 100."))
