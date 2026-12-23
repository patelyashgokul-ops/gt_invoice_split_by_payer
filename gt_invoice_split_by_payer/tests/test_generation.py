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
