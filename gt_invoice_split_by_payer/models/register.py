from odoo import _, api, fields, models

from .account_move import GROUP


class Register(models.Model):
    _inherit = 'gt.invoice.split'
    _rec_name = 'reference'
    _order = 'id desc'

    reference = fields.Char(compute='_identity', store=True, index=True)
    customer_id = fields.Many2one('res.partner', compute='_identity', store=True, index=True, ondelete='restrict')
    payer_count = fields.Integer(compute='_figures')
    original_net = fields.Monetary(compute='_figures')
    original_tax = fields.Monetary(compute='_figures')
    compared_net = fields.Monetary(compute='_figures')
    compared_tax = fields.Monetary(compute='_figures')
    compared_total = fields.Monetary(compute='_figures')
    delta_net = fields.Monetary(compute='_figures')
    delta_tax = fields.Monetary(compute='_figures')
    delta_total = fields.Monetary(compute='_figures')
    outdated = fields.Boolean(compute='_stale')

    @api.depends('source_snapshot', 'source_move_id.partner_id')
    def _identity(self):
        for split in self:
            split.reference = f'SPL/{split.id:06d}'
            split.customer_id = (split.source_snapshot or {}).get('customer') or split.source_move_id.partner_id

    @api.depends('source_snapshot', 'validation_snapshot', 'generation_snapshot', 'payer_ids',
                 'source_move_id.amount_untaxed', 'source_move_id.amount_tax', 'original_total')
    def _figures(self):
        for split in self:
            src = split.source_snapshot
            move = split.source_move_id
            split.payer_count = len(split.payer_ids)
            split.original_net = float(src['untaxed']) if src else move.amount_untaxed
            split.original_tax = float(src['tax']) if src else move.amount_tax
            totals = (split.generation_snapshot or {}).get('totals') or (
                split.validation_snapshot or {}).get('reconciliation', {}).get('totals', [0]*3)
            split.compared_net, split.compared_tax, split.compared_total = totals
            split.delta_net = totals[0] - split.original_net
            split.delta_tax = totals[1] - split.original_tax
            split.delta_total = totals[2] - split.original_total if src else 0

    @api.depends('state', 'source_move_id.gt_revision', 'source_move_id.gt_role')
    def _stale(self):
        for split in self:
            move = split.source_move_id
            split.outdated = split.state == 'validated' and (
                bool(move.gt_role) or move.gt_revision != split.source_revision
                or move._gt_snapshot()[1] != split.source_fingerprint)

    def action_original(self):
        self.ensure_one()
        self.check_access('read')
        self.source_move_id.check_access('read')
        return self.source_move_id._get_records_action()


class Payer(models.Model):
    _inherit = 'gt.invoice.split.payer'

    preview_net = fields.Monetary(compute='_amounts')
    preview_tax = fields.Monetary(compute='_amounts')
    preview_total = fields.Monetary(compute='_amounts')
    generated_total = fields.Monetary(compute='_amounts')
    invoice_state = fields.Selection(related='generated_move_id.state', compute_sudo=False)
    payment_status = fields.Selection(related='generated_move_id.payment_state', compute_sudo=False)
    outstanding = fields.Monetary(compute='_balance')

    @api.depends('generated_move_id.state', 'generated_move_id.amount_residual')
    def _balance(self):
        for row in self:
            move = row.generated_move_id
            row.outstanding = move.amount_residual if move.state == 'posted' else 0

    @api.depends('split_id.validation_snapshot', 'split_id.generation_snapshot')
    def _amounts(self):
        for row in self:
            split = row.split_id
            index = split.payer_ids.ids.index(row.id)
            preview = split.validation_snapshot
            actual = split.generation_snapshot
            row.preview_net, row.preview_tax, row.preview_total = (
                preview['proposals'][index]['totals'] if preview else [0]*3)
            row.generated_total = actual['invoices'][index]['amounts'][2] if actual else 0


class Distribution(models.Model):
    _inherit = 'gt.invoice.split.allocation'

    description = fields.Char(compute='_details')
    quantity = fields.Float(compute='_details')
    unit_price = fields.Float(compute='_details', digits='Product Price')
    discount = fields.Float(compute='_details')
    original_net = fields.Monetary(compute='_details')
    analytic = fields.Json(compute='_details')

    @api.depends('source_line_snapshot')
    def _details(self):
        for row in self:
            line = row.source_line_snapshot
            row.description = line['name']
            row.quantity = float(line['quantity'])
            row.unit_price = float(line['unit_price'])
            row.discount = float(line['discount'])
            row.original_net = float(line['net'])
            row.analytic = line['analytic']


class History(models.Model):
    _inherit = 'account.move'

    gt_history_count = fields.Integer(compute='_gt_history', groups=GROUP)

    @api.depends('gt_source_split_ids')
    @api.depends_context('uid', 'company')
    def _gt_history(self):
        for move in self:
            move.gt_history_count = len(move.gt_source_split_ids)

    def action_gt_history(self):
        self.ensure_one()
        self.check_access('read')
        records = self.env['gt.invoice.split'].search([('source_move_id', '=', self.id)])
        return records._get_records_action(name=_("Split History"), context={'create': False})

