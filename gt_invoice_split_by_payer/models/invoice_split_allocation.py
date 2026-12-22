from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class InvoiceSplitAllocation(models.Model):
    _name = 'gt.invoice.split.allocation'
    _inherit = 'gt.split.access'
    _description = 'Invoice Split Line Evidence'
    _rec_name = 'source_move_line_id'

    split_id = fields.Many2one('gt.invoice.split', required=True, check_company=True,
                               ondelete='restrict', index=True, copy=False)
    company_id = fields.Many2one(related='split_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='split_id.currency_id')
    payer_id = fields.Many2one('gt.invoice.split.payer', required=True, check_company=True,
                               ondelete='restrict', index=True, copy=False)
    source_move_line_id = fields.Many2one('account.move.line', required=True, check_company=True,
                                          ondelete='restrict', index=True, copy=False)
    generated_move_line_id = fields.Many2one('account.move.line', check_company=True, readonly=True,
                                             ondelete='restrict', index=True, copy=False)
    source_line_snapshot = fields.Json(readonly=True, copy=False)
    allocated_untaxed_amount = fields.Monetary(readonly=True, copy=False)
    allocated_tax_amount = fields.Monetary(readonly=True, copy=False)
    allocated_total_amount = fields.Monetary(readonly=True, copy=False)
    _unique_pair = models.Constraint('UNIQUE(payer_id, source_move_line_id)', 'Duplicate line allocation.')

    @api.constrains('split_id', 'payer_id', 'source_move_line_id', 'generated_move_line_id')
    def _check_links(self):
        for row in self:
            source = row.source_move_line_id
            child = row.generated_move_line_id
            if (row.payer_id.split_id != row.split_id or source.display_type != 'product'
                    or source.move_id != row.split_id.source_move_id
                    or (child and (child.move_id != row.payer_id.generated_move_id
                                   or child.display_type != 'product'))):
                raise ValidationError(_("Charge lines must belong to the split source and payer invoice."))
