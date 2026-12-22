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

