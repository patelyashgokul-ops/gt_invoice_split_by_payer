from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from . import test_preview


class TestGeneration(test_preview.SplitCase):
    wizard = test_preview.TestPreview.wizard

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ten = cls.tax_sale_a.copy(dict(name='Generation ten', amount_type='percent', amount=10,
                                           include_base_amount=False))
        cls.second, cls.third = cls.env['res.partner'].create([dict(name=n) for n in ('Second', 'Third')])

    def validated(self, price=300, shares=(33.33, 33.33, None), mode='percentage', discount=0, taxes=None):
        move = self.invoice(price, tax_ids=self.ten if taxes is None else taxes)
        move.invoice_line_ids.discount = discount
        w = self.wizard(move, shares, mode)
        self.assertEqual(w.preview_state, 'valid', w.validation_message)
        w.billing_responsibility_confirmed = True
        w.action_validate()
        return w

    def test_generate(self):
        for args, expected in [
            ((), [109.99, 109.99, 110.02]),
            ((1000, (440, 385, None), 'fixed'), [440, 385, 275]),
            ((1000, (60, 40), 'percentage', 20), [528, 352]),
            ((100, (50, 50), 'percentage', 0, self.ten.browse()), [50, 50]),
        ]:
            with self.subTest(args=args):
                w = self.validated(*args)
                w.action_generate()
                children = w.split_id.payer_ids.generated_move_id
                self.assertEqual(children.mapped('amount_total'), expected)
                self.assertEqual(set(children.mapped('state')), {'draft'})
                self.assertEqual(w.source_move_id.state, 'cancel')
                self.assertEqual(w.split_id.allocation_ids.generated_move_line_id, children.invoice_line_ids)
                with self.assertRaises(ValidationError):
                    w.action_generate()

    def test_accounting(self):
        w = self.validated()
        w.action_generate()
        split = w.split_id
        moves = split.payer_ids.generated_move_id.with_env(self.env)
        before = split.generation_snapshot
        moves.action_post()
        self.assertEqual(set(moves.mapped('state')), {'posted'})
        for amount in (40, 69.99):
            self.env['account.payment.register'].with_context(
                active_model='account.move', active_ids=moves[0].ids).create(dict(amount=amount))._create_payments()
            self.assertEqual(moves[1:].mapped('amount_residual'), [109.99, 110.02])
        self.assertTrue(moves[0].line_ids.filtered(lambda l: l.display_type == 'payment_term').reconciled)
        self.assertEqual(before, split.generation_snapshot)
        self.assertEqual(moves[1]._reverse_moves().move_type, 'out_refund')

    def test_atomic(self):
        w = self.validated()
        source = w.source_move_id
        cls = type(source)
        original = cls.create
        created = []
        def fail(model, vals):
            child = original(model, vals)
            created.append(child)
            if len(created) == 3:
                raise ValidationError('third')
            return child
        with patch.object(cls, 'create', fail), self.assertRaisesRegex(ValidationError, 'third'):
            w.action_generate()
        self.assertFalse(any(m.exists() for m in created))
        self.assertFalse(source.gt_role)
        self.assertEqual(source.state, 'draft')
        self.assertEqual(w.split_id.state, 'validated')
        w.action_generate()

    def test_protection(self):
        w = self.validated()
        w.action_generate()
        source = w.source_move_id
        child = w.split_id.payer_ids[0].generated_move_id
        for move in (source, child):
            for action in (move.button_draft, move.button_cancel, move.unlink, move.invoice_line_ids.unlink,
                           lambda: move.write({'state': 'posted'}), lambda: move.write({'gt_role': False}),
                           lambda: move.invoice_line_ids.write({'price_unit': 1}),
                           lambda: move.write({'invoice_line_ids': [Command.create(dict(price_unit=1))]})):
                with self.assertRaises((AccessError, ValidationError)), self.env.cr.savepoint():
                    action()
        for action in (source.action_post, source._post, source.copy, child.action_gt_split):
            with self.assertRaises(ValidationError):
                action()
        self.ten.amount = 12
        with self.assertRaises(ValidationError):
            child.action_post()

    def test_dimensions(self):
        plan = self.env['account.analytic.plan'].sudo().create(dict(name='Split projects'))
        analytic = self.env['account.analytic.account'].sudo().create(dict(name='Project', plan_id=plan.id))
        term = self.env.ref('account.account_payment_term_30days')
        self.second.property_payment_term_id = term
        account = self.second.property_account_receivable_id.copy()
        self.second.property_account_receivable_id = account
        taxes = self.ten | self.ten.copy(dict(name='Additional', amount=5))
        move = self.invoice(200, tax_ids=taxes)
        move.invoice_line_ids.analytic_distribution = {str(analytic.id): 100}
        move.invoice_line_ids = [Command.create(dict(name='Other', price_unit=100,
            account_id=move.invoice_line_ids.account_id.id, tax_ids=[Command.set(taxes.ids)]))]
        w = self.wizard(move)
        w.billing_responsibility_confirmed = True
        w.action_validate()
        w.action_generate()
        child = w.split_id.payer_ids[-1].generated_move_id
        self.assertEqual(child.invoice_payment_term_id, term)
        self.assertEqual(child.line_ids.filtered(lambda l: l.display_type == 'payment_term').account_id, account)
        self.assertEqual(child.amount_total, 172.5)
        self.assertEqual(len(w.split_id.allocation_ids), 4)

    def test_stale_and_security(self):
        w = self.validated()
        with self.assertRaises(AccessError):
            w.with_env(self.env).action_generate()
        with self.assertRaises(AccessError):
            w.with_context(_gt_evidence=True).write({'preview_fingerprint': 'fake'})
        w.source_move_id.invoice_line_ids.price_unit = 600
        with self.assertRaises(ValidationError):
            w.action_generate()
        self.assertFalse(w.split_id.payer_ids.generated_move_id)

    def test_failure_boundaries(self):
        from ..models import generation
        w = self.validated()
        Move = self.env['account.move']
        Line = self.env['account.move.line']
        counts = Move.search_count([]), Line.search_count([])
        for obj, method in [(type(Move), 'create'), (generation, 'actual'), (type(Move), '_gt_mark'),
                            (type(Move), 'button_cancel')]:
            with self.subTest(method=method), patch.object(obj, method, side_effect=ValidationError(method)):
                with self.assertRaisesRegex(ValidationError, method):
                    w.action_generate()
                self.assertEqual(counts, (Move.search_count([]), Line.search_count([])))
                self.assertEqual(w.source_move_id.state, 'draft')
                self.assertFalse(w.split_id.allocation_ids)
                self.assertFalse(w.split_id.payer_ids.generated_move_id)
        w.action_generate()

    def test_workloads(self):
        import logging
        import time
        partners = self.env['res.partner'].create([dict(name=f'Generation {i}') for i in range(50)])
        line = dict(name='Service', price_unit=100, account_id=self.company_data['default_account_revenue'].id,
                    tax_ids=[Command.set(self.ten.ids)])
        for count, size in [(2, 1), (5, 10), (20, 50), (50, 100)]:
            move = self._create_invoice(invoice_line_ids=[Command.create(line.copy()) for i in range(size)])
            w = self.Split.env['gt.invoice.split.wizard'].create(dict(source_move_id=move.id,
                payer_line_ids=[Command.create(dict(partner_id=p.id, percentage=100/count)) for p in partners[:count]]))
            w.action_preview()
            w.billing_responsibility_confirmed = True
            w.action_validate()
            start = time.perf_counter()
            w.action_generate()
            logging.getLogger(__name__).info('Generated %d x %d in %.3fs', count, size, time.perf_counter() - start)
            self.assertEqual(len(w.split_id.allocation_ids), count * size)
