from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from .common import SplitCase


class TestPreview(SplitCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ten = cls.tax_sale_a.copy(dict(name='Preview ten', amount_type='percent', amount=10,
                                           include_base_amount=False))
        cls.second = cls.env['res.partner'].create({'name': 'Second payer'})
        cls.third = cls.env['res.partner'].create({'name': 'Third payer'})

    def wizard(self, move, shares=(50, 50), mode='percentage'):
        action = move.with_user(self.billing).action_gt_split()
        wizard = self.Split.env[action['res_model']].browse(action['res_id'])
        key = 'percentage' if mode == 'percentage' else 'requested_amount'
        wizard.write(dict(allocation_mode=mode, payer_line_ids=[
            Command.create({'partner_id': p.id, key: s or 0, 'is_remainder': s is None})
            for p, s in zip((self.partner_a, self.second, self.third), shares)]))
        wizard.action_preview()
        return wizard

    def test_examples(self):
        for price, tax, discount, shares, mode, expected in [
            (100, self.ten.browse(), 0, (33.33, 33.33, None), 'percentage', [33.33, 33.33, 33.34]),
            (300, self.ten, 0, (33.33, 33.33, None), 'percentage', [109.99, 109.99, 110.02]),
            (1000, self.ten, 0, (440, 385, None), 'fixed', [440, 385, 275]),
            (1000, self.ten, 20, (60, 40), 'percentage', [528, 352]),
        ]:
            with self.subTest(price=price, discount=discount):
                move = self.invoice(price, tax_ids=tax)
                move.invoice_line_ids.discount = discount
                w = self.wizard(move, shares, mode)
                self.assertEqual(w.preview_state, 'valid', w.validation_message)
                self.assertEqual(w.payer_line_ids.mapped('gross'), expected)
                w.billing_responsibility_confirmed = True
                w.action_validate()
                self.assertEqual(w.split_id.state, 'validated')
                self.assertEqual(w.split_id.validation_snapshot['reconciliation']['charges'][0]['discount'],
                                 20000 if discount else 0)


    def test_rates(self):
        zero = self.ten.copy(dict(name='Preview zero', amount=0))
        high = self.ten.copy(dict(name='Preview eighteen', amount=18))
        for rounding in ('round_per_line', 'round_globally'):
            self.env.company.sudo().tax_calculation_rounding_method = rounding
            for taxes, total in ((zero, 100), (high, 118), (high | self.ten, 128)):
                with self.subTest(rounding=rounding, taxes=taxes):
                    w = self.wizard(self.invoice(tax_ids=taxes))
                    self.assertEqual(w.preview_state, 'valid', w.validation_message)
                    self.assertEqual(w.proposed_gross, total)
                    self.assertEqual(w.proposed_tax, total - 100)

    def test_rounding(self):
        self.env.company.sudo().tax_calculation_rounding_method = 'round_per_line'
        w = self.wizard(self.invoice(.10, tax_ids=self.ten), (.06, .05), 'fixed')
        self.assertEqual(w.preview_state, 'invalid')
        self.assertIn('rounding', w.validation_message)
        self.assertEqual(w.payer_line_ids.mapped('target'), [.06, .05])
        self.assertLessEqual(w._calculate()['attempts'], 48)
        with self.assertRaises(ValidationError):
            w.action_validate()
        w = self.wizard(self.invoice(.07, tax_ids=self.ten), (20, 80))
        self.assertEqual(w.preview_state, 'valid', w.validation_message)
        self.assertEqual(w.payer_line_ids.mapped('gross'), [.02, .06])
        self.assertEqual(w._calculate()['attempts'], 1)

    def test_changed(self):
        for field, value in [('quantity', 2), ('discount', 20), ('price_unit', 150)]:
            w = self.wizard(self.invoice())
            w.billing_responsibility_confirmed = True
            w.source_move_id.invoice_line_ids.write({field: value})
            w.action_validate()
            self.assertEqual(w.preview_state, 'stale')
            self.assertFalse(w.split_id)
        w = self.wizard(self.invoice(tax_ids=self.ten))
        w.billing_responsibility_confirmed = True
        self.ten.amount = 11
        w.action_validate()
        self.assertEqual(w.preview_state, 'stale')
        w = self.wizard(self.move)
        w.payer_line_ids[-1].partner_id = self.third
        self.assertEqual(w.preview_state, 'stale')
        w.action_preview()
        w.allocation_mode = 'fixed'
        self.assertEqual(w.preview_state, 'stale')
        w.action_preview()
        self.assertEqual(w.preview_state, 'invalid')

    def test_mapping(self):
        move = self.invoice(tax_ids=self.ten)
        w = self.wizard(move)
        fp = self.env['account.fiscal.position'].create({'name': 'Equivalent'})
        self.ten.fiscal_position_ids = [Command.link(fp.id)]
        self.second.property_account_position_id = fp
        w.billing_responsibility_confirmed = True
        w.action_validate()
        self.assertEqual(w.preview_state, 'stale')
        w.action_preview()
        self.assertEqual(w.preview_state, 'valid', w.validation_message)
        term = self.env.ref('account.account_payment_term_30days')
        self.second.property_payment_term_id = term
        w.billing_responsibility_confirmed = True
        w.action_validate()
        self.assertEqual(w.preview_state, 'stale')
        w.action_preview()
        self.assertEqual(w._calculate()['configuration']['payers'][1]['invoice']['invoice_payment_term_id'], term.id)
        w.payer_line_ids[-1].partner_id = self.partner_b
        w.action_preview()
        self.assertEqual(w.preview_state, 'invalid')
        self.assertIn('partner_b', w.validation_message)
        w.payer_line_ids[-1].partner_id = self.second
        fp.account_ids = [Command.create(dict(account_src_id=move.invoice_line_ids.account_id.id,
                                              account_dest_id=self.company_data['default_account_expense'].id))]
        w.action_preview()
        self.assertEqual(w.preview_state, 'invalid', w.validation_message)

    def test_protection(self):
        from odoo.tests import new_test_user
        w = self.wizard(self.move)
        other = new_test_user(self.env(su=True), login='previewother', company_id=self.env.company.id,
            company_ids=[Command.set(self.env.company.ids)],
            groups='base.group_user,account.group_account_invoice,gt_invoice_split_by_payer.group_split_user')
        with self.assertRaises(AccessError):
            w.with_user(other).action_preview()
        with self.assertRaises(AccessError):
            self.move.action_gt_split()
        for record, vals in [(w, dict(source_move_id=self.invoice().id)), (w, dict(preview_fingerprint='fake')),
                             (w, dict(proposed_tax=9)), (w.payer_line_ids, dict(gross=1))]:
            with self.assertRaises(AccessError):
                record.with_context(internal=True).write(vals)
        with self.assertRaises(AccessError):
            self.Split.env[w._name].with_context(default_preview_fingerprint='x').create({'source_move_id': self.move.id})
        with self.assertRaises(ValidationError):
            w.action_validate()
        w.billing_responsibility_confirmed = True
        w.action_validate()
        for vals in (dict(validation_snapshot={}), dict(state='validated'), dict(validated_by_id=False)):
            with self.assertRaises(AccessError):
                w.split_id.write(vals)
        with self.assertRaises(AccessError):
            w.split_id.payer_ids.write(dict(percentage=12))

    def test_side_effects(self):
        move = self.invoice(tax_ids=self.ten)
        def evidence():
            return (move._gt_snapshot(), move.line_ids.ids, move.name, move.state,
                    [self.env[m].sudo().search_count([]) for m in
                     ('account.move', 'account.move.line', 'account.payment', 'mail.mail')],
                    move.journal_id.id, move.highest_name)
        before = evidence()
        w = self.wizard(move)
        first = w.preview_fingerprint
        w.action_preview()
        self.assertEqual(first, w.preview_fingerprint)
        self.assertFalse(move.with_user(self.billing).gt_source_split_ids)
        w.billing_responsibility_confirmed = True
        with self.assertRaises(RuntimeError), self.env.cr.savepoint():
            w.action_validate()
            self.assertTrue(w.split_id)
            raise RuntimeError()
        self.assertFalse(w.split_id)
        w.action_validate()
        self.assertEqual(before, evidence())
        self.assertFalse(move._gt_has_split_link())

    def test_limit(self):
        import logging
        import time
        partners = self.env['res.partner'].create([dict(name=f'Preview {i}') for i in range(50)])
        line = dict(name='Project', price_unit=100, account_id=self.company_data['default_account_revenue'].id,
                    tax_ids=[Command.set(self.ten.ids)])
        move = self._create_invoice(invoice_line_ids=[Command.create(line.copy()) for i in range(100)])
        w = self.Split.env['gt.invoice.split.wizard'].create(dict(source_move_id=move.id,
            payer_line_ids=[Command.create(dict(partner_id=p.id, percentage=2)) for p in partners]))
        start = time.perf_counter()
        w.action_preview()
        logging.getLogger(__name__).info('50 payers x 100 charges preview %.3fs', time.perf_counter() - start)
        self.assertEqual(w.preview_state, 'valid', w.validation_message)
        self.assertEqual(w.proposed_gross, 11000)
        move.invoice_line_ids = [Command.create(line)]
        with self.assertRaises(ValidationError):
            move.with_user(self.billing).action_gt_split()



    def test_currency(self):
        currency = self.env['res.currency'].sudo().create(dict(name='XSP', symbol='X', rounding=1))
        data = self.setup_other_company(currency_id=currency.id)
        company = data['company']
        self.billing.sudo().company_ids = [Command.link(company.id)]
        ctx = dict(allowed_company_ids=company.ids)
        tax = self.env['account.tax'].with_company(company).create(dict(
            name='Ten XSP', amount=10, amount_type='percent', type_tax_use='sale'))
        for step, finer in [(1, .05), (.05, .01), (.01, .001), (.001, .0001)]:
            with self.subTest(step=step):
                self.assertEqual(currency.rounding, step)
                move = self.env['account.move'].with_company(company).create(dict(
                    partner_id=self.third.id, move_type='out_invoice', currency_id=currency.id,
                    invoice_line_ids=[Command.create(dict(name='Job', price_unit=100, quantity=1,
                        account_id=data['default_account_revenue'].id, tax_ids=[Command.set(tax.ids)]))]))
                w = self.Split.env['gt.invoice.split.wizard'].with_context(**ctx).create(dict(
                    source_move_id=move.id, allocation_mode='fixed'))
                w.env['gt.invoice.split.wizard.line'].create([
                    dict(wizard_id=w.id, partner_id=p.id, requested_amount=v)
                    for p, v in [(self.partner_a, 44), (self.second, 66)]])
                w.action_preview()
                self.assertEqual(w.preview_state, 'valid', w.validation_message)
                self.assertEqual(w.payer_line_ids.mapped('gross'), [44, 66])
                w.billing_responsibility_confirmed = True
                currency.rounding = finer
                w.action_validate()
                self.assertEqual(w.preview_state, 'stale')

    def test_unsupported(self):
        for values in [dict(amount_type='fixed'), dict(price_include_override='tax_included'),
                       dict(include_base_amount=True), dict(amount=-10), dict(amount_type='group')]:
            with self.subTest(values=values):
                tax = self.ten.copy(dict(values, name='Trial ' + str(values)))
                with self.assertRaises(ValidationError):
                    self.invoice(tax_ids=tax).with_user(self.billing).action_gt_split()
        term = self.env['account.payment.term'].create(dict(name='Early', early_discount=True))
        self.second.property_payment_term_id = term
        self.assertEqual(self.wizard(self.move).preview_state, 'invalid')
        cash = self.env['account.cash.rounding'].create(dict(name='Coin', rounding=.05, strategy='biggest_tax'))
        with self.assertRaises(ValidationError):
            self.invoice(invoice_cash_rounding_id=cash).with_user(self.billing).action_gt_split()

    def test_restricted_source(self):
        w = self.wizard(self.move)
        other = self.env['res.company'].sudo().create({'name': 'Outside'})
        payer = self.env['res.partner'].sudo().create(dict(name='Foreign', company_id=other.id))
        with self.assertRaises((AccessError, ValidationError)):
            w.payer_line_ids[0].partner_id = payer
        self.env['ir.access'].sudo().create({
            'name': 'Restricted draft', 'model_id': self.env['ir.model']._get_id('account.move'),
            'operation': 'crud', 'domain': str([('id', '!=', self.move.id)])})
        with self.assertRaises(AccessError):
            w.read(['source_gross'])
        with self.assertRaises(AccessError):
            w.action_preview()

    def test_analytic(self):
        plan = self.env['account.analytic.plan'].sudo().create(dict(name='Projects test'))
        analytic = self.env['account.analytic.account'].sudo().create(dict(name='Site', plan_id=plan.id))
        self.move.invoice_line_ids.analytic_distribution = {str(analytic.id): 100}
        w = self.wizard(self.move)
        for proposal in w._calculate()['proposals']:
            self.assertEqual(proposal['lines'][0]['values']['analytic_distribution'], {str(analytic.id): 100})
            self.assertEqual(proposal['lines'][0]['net'], 50)


    def test_wrong_components_and_partial_failure(self):
        from unittest.mock import patch
        from ..services import invoice_preview
        native = invoice_preview.native
        move = self.invoice(tax_ids=self.ten)
        w = self.wizard(move)
        before = move._gt_snapshot()
        count = self.env['account.move'].search_count([])

        def shifted(draft, money):
            totals, buckets, rows = native(draft, money)
            if not draft.id:
                totals[0] -= 1
                totals[1] += 1
            return totals, buckets, rows

        with patch.object(invoice_preview, 'native', shifted):
            w.action_preview()
            self.assertEqual(w.preview_state, 'invalid')
            self.assertEqual(w.delta_gross, 0)
            self.assertEqual(w.delta_tax, .02)
            self.assertEqual(w.delta_net, -.02)

        def partial(draft, money):
            if not draft.id and draft.partner_id == self.second:
                raise ValidationError('Second payer failure')
            return native(draft, money)

        with patch.object(invoice_preview, 'native', partial):
            w.action_preview()
            self.assertEqual(w.preview_state, 'invalid')
            self.assertIn('Second payer failure', w.validation_message)
        self.assertEqual(before, move._gt_snapshot())
        self.assertEqual(count, self.env['account.move'].search_count([]))

    def test_tax_evidence(self):
        move = self.invoice(tax_ids=self.ten)
        w = self.wizard(move)
        part = self.ten.invoice_repartition_line_ids.filtered(lambda r: r.repartition_type == 'tax')
        tag = self.env['account.account.tag'].create(dict(name='Preview tag', applicability='taxes'))
        part.tag_ids = [Command.link(tag.id)]
        w.billing_responsibility_confirmed = True
        w.action_validate()
        self.assertEqual(w.preview_state, 'stale')
        w.action_preview()
        self.assertEqual(w.preview_state, 'invalid')
        part.tag_ids = [Command.unlink(tag.id)]
        part.account_id = self.company_data['default_account_expense']
        w.action_preview()
        self.assertEqual(w.preview_state, 'invalid')

    def test_receivable(self):
        self.second.property_account_receivable_id = False
        self.assertFalse(self.second.property_account_receivable_id)
        w = self.wizard(self.move)
        self.assertEqual(w.preview_state, 'invalid')
        self.assertIn('receivable', w.validation_message)

