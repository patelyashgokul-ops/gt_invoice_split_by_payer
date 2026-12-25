"""Only the owning wizard may initiate a batch. All amounts use currency increments."""
from collections import Counter

from odoo import Command, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.translate import LazyTranslate

from .invoice_split import SplitAccess, _EVIDENCE
from ..services.invoice_preview import configuration, digest, native, preview, tax_definition
from ..services.allocation_engine import number, units

_ = LazyTranslate(__name__)


def require(condition):
    if not condition:
        raise ValidationError(_("The split no longer matches the approved accounting values. "
                                "Review the invoice and accounting settings before proceeding."))


def actual(move, config, proposal):
    move.check_access('read')
    move.line_ids.check_access('read')
    currency = move.currency_id
    step = number(currency.rounding)

    def money(value):
        return units(currency.round(float(value)), step)

    for key, expected in config['invoice'].items():
        value = move[key]
        if key.endswith('_id'):
            value = value.id
        elif key in ('date', 'invoice_date'):
            value = fields.Date.to_string(value)
        require(value == expected)
    require(move.state == 'draft' and not move.posted_before and move.auto_post == 'no')
    totals, buckets, rows = native(move, money)
    amounts = [move.amount_untaxed, move.amount_tax, move.amount_total]
    require(totals == list(map(money, amounts)) == list(map(money, proposal['totals']))
            and totals[2] == money(proposal['target']) and dict(buckets) == proposal['buckets'])
    terms = move.line_ids.filtered(lambda l: l.display_type == 'payment_term')
    expected_terms = sorted((fields.Date.to_date(key['date_maturity']), money(vals['balance'])) for key, vals in move.needed_terms)
    require(terms and terms.account_id.ids == [config['receivable']]
            and all(t.date_maturity and t.partner_id.id == config['commercial'] for t in terms)
            and sorted((t.date_maturity, money(t.balance)) for t in terms) == expected_terms
            and sum(money(t.balance) for t in terms) == totals[2])
    require(not sum(money(l.balance) for l in move.line_ids)
            and all(l.display_type in ('product', 'tax', 'payment_term')
                    and l.currency_id == currency and money(l.amount_currency) == money(l.balance)
                    for l in move.line_ids))
    lines = move.invoice_line_ids.sorted('id')
    require(len(lines) == len(rows) == len(proposal['lines']))
    charges = []
    for line, plan, (net, tags) in zip(lines, proposal['lines'], rows, strict=True):
        line._gt_check_charge()
        values = plan['values']
        for key, expected in values.items():
            value = line[key]
            if key == 'tax_ids':
                value, expected = sorted(value.ids), expected[0][2]
            elif key.endswith('_id'):
                value = value.id
            require(value == expected)
        discount = money(number(line.quantity) * number(line.price_unit) * number(line.discount) / 100)
        require(net == money(-line.balance) == money(line.price_subtotal) == money(plan['net'])
                and sorted(line.tax_tag_ids.ids) == tags and discount == plan['discount_units'])
        charges.append(dict(id=line.id, source=plan['source'], net=net, discount=discount,
                            tags=tags, analytic=line.analytic_distribution))
    return dict(move=move.id, partner=move.partner_id.id, amounts=amounts, buckets=dict(buckets),
                terms=[[t.id, str(t.date_maturity), money(t.balance)] for t in terms.sorted('id')],
                charges=charges)


class Split(models.Model):
    _inherit = 'gt.invoice.split'

    _active_source = models.UniqueIndex("(source_move_id) WHERE state = 'generated'",
                                        "This invoice has already been split.")
    generation_snapshot = fields.Json(readonly=True, copy=False)
    generation_fingerprint = fields.Char(readonly=True, copy=False)

    def _generate(self, wizard):
        self.ensure_one()
        self.check_access('write')
        source = self.source_move_id
        source.check_access('read')
        source.check_access('write')
        source.lock_for_update()
        self.lock_for_update()
        source.invalidate_recordset()
        self.invalidate_recordset()
        if self.state == 'generated' or source.gt_role:
            raise ValidationError(_("This invoice has already been split."))
        payers = self.payer_ids
        payers.check_access('read')
        payers.check_access('write')
        require(self.source_revision == source.gt_revision and self.state == 'validated' and self.company_id == source.company_id
                and not self.allocation_ids and not payers.generated_move_id
                and wizard.source_move_id == source and self.validated_by_id == self.env.user
                and wizard.allocation_mode == self.allocation_mode)
        source.line_ids.check_access('read')
        source.line_ids.lock_for_update()
        source.line_ids.invalidate_recordset()
        wizard.payer_line_ids.check_access('read')
        require(len(wizard.payer_line_ids) == len(payers))
        for line, payer in zip(wizard.payer_line_ids, payers, strict=True):
            require(all(line[key] == payer[key] for key in ('partner_id', 'percentage', 'sequence',
                                                            'is_remainder', 'requested_amount')))
        for payer in payers:
            payer._check_payer()
        data = preview(source, self.allocation_mode, payers)
        require(not data['errors'] and data['reconciliation']['valid']
                and data['source_fingerprint'] == self.source_fingerprint
                and data['fingerprint'] == self.validation_fingerprint == wizard.preview_fingerprint)
        require(not source.payment_ids and not source.line_ids.matched_debit_ids
                and not source.line_ids.matched_credit_ids)
        Move = self.env['account.move']
        Move.check_access('create')
        records, allocations = [], []
        snapshots = {line['id']: line for line in data['source']['lines']}
        buckets, nets, discounts = Counter(), Counter(), Counter()
        for payer, config, proposal in zip(payers, data['configuration']['payers'], data['proposals'], strict=True):
            child = Move.create(dict(config['invoice'], invoice_line_ids=[
                Command.create(dict(row['values'])) for row in proposal['lines']]))
            child.flush_recordset()
            evidence = actual(child, config, proposal)
            evidence['payer'] = payer.id
            records.append(evidence)
            buckets.update(evidence['buckets'])
            super(SplitAccess, payer).write({'generated_move_id': child.id})
            child._gt_mark('payer')
            for row in evidence['charges']:
                key = row['source']
                nets[key] += row['net']
                discounts[key] += row['discount']
                allocations.append(dict(split_id=self.id, payer_id=payer.id, source_move_line_id=key,
                    generated_move_line_id=row['id'], source_line_snapshot=snapshots[key],
                    allocated_untaxed_amount=float(number(data['increment']) * row['net'])))
        check = data['reconciliation']
        require(buckets == Counter(check['expected_buckets']))
        for line in check['charges']:
            key = line['source']
            require(nets[key] == line['expected_net'] and discounts[key] == line['expected_discount']
                    and line['analytic_valid'])
        totals = [source.currency_id.round(sum(col)) for col in zip(*(r['amounts'] for r in records))]
        require(totals == check['totals'])
        # Evidence is read-only to every user. Elevate only this server-built batch,
        # after checking source, payer and generated line access and all values.
        evidence_model = self.env['gt.invoice.split.allocation'].sudo().with_context(_gt_evidence=_EVIDENCE)
        super(SplitAccess, evidence_model).create(allocations)
        source.button_cancel()
        require(source.state == 'cancel' and not source.posted_before)
        source._gt_mark('source')
        snapshot = dict(version=4, validation=data['fingerprint'], invoices=records, totals=totals,
                        buckets=dict(buckets), billing_confirmed=True)
        super(SplitAccess, self).write(dict(state='generated', generation_snapshot=snapshot,
            generation_fingerprint=digest(snapshot), generated_by_id=self.env.uid, generated_at=fields.Datetime.now()))

    def _verify_child(self, child, payer):
        # Internal comparison only. Ordinary accountants can post without split read rights.
        require(payer.generated_move_id == child)
        self._verify_payers(payer)

    def _verify_payers(self, payers):
        """Verify common evidence once per operation, then every requested invoice."""
        self.ensure_one()
        snapshot = self.generation_snapshot
        require(self.state == 'generated' and self.source_move_id.gt_role == 'source'
                and self.source_move_id.state == 'cancel' and digest(snapshot) == self.generation_fingerprint
                and payers and payers.split_id == self)
        validated = self.validation_snapshot
        settings = validated['configuration']
        source = self.source_move_id
        charges = source.invoice_line_ids.filtered(lambda l: l.display_type == 'product')
        require(source._gt_snapshot()[1] == self.source_fingerprint
                and digest([tax_definition(t) for t in charges.tax_ids.sorted('id')]) == digest(settings['taxes'])
                and self.company_id.tax_calculation_rounding_method == settings['rounding'])
        positions = {pid: i for i, pid in enumerate(self.payer_ids.ids)}
        for payer in payers:
            require(payer.id in positions and payer.generated_move_id)
            index = positions[payer.id]
            config = settings['payers'][index]
            require(digest(configuration(source, payer.partner_id, charges)) == digest(config))
            observed = actual(payer.generated_move_id, config, validated['proposals'][index])
            observed['payer'] = payer.id
            require(observed == snapshot['invoices'][index])

    generated_count = fields.Integer(compute='_completion')
    actual_net = fields.Monetary(compute='_completion')
    actual_tax = fields.Monetary(compute='_completion')
    actual_gross = fields.Monetary(compute='_completion')

    @api.depends('generation_snapshot')
    def _completion(self):
        for split in self:
            snapshot = split.generation_snapshot or {}
            split.generated_count = len(snapshot.get('invoices', []))
            split.actual_net, split.actual_tax, split.actual_gross = snapshot.get('totals', [0, 0, 0])

    def action_children(self):
        self.ensure_one()
        self.check_access('read')
        require(self.state in ('generated', 'reversed'))
        children = self.payer_ids.generated_move_id
        children.check_access('read')
        return children._get_records_action(
            name=self.env._("Split Invoices"), context={'create': False},
            views=[(self.env.ref('gt_invoice_split_by_payer.payer_list').id, 'list'), (False, 'form')])



    original_total = fields.Monetary(compute='_original')

    @api.depends('source_snapshot', 'source_move_id.amount_total')
    def _original(self):
        for split in self:
            split.original_total = float(split.source_snapshot['gross']) if split.source_snapshot else split.source_move_id.amount_total
