from odoo import models
from odoo.exceptions import ValidationError
from .common import SplitCase


class TestSource(SplitCase):
    def check(self, move):
        return move.with_user(self.billing)._gt_check_source(self.env.company)

    def test_manual_and_tax(self):
        self.assertEqual(self.check(self.move).ids, self.move.invoice_line_ids.ids)
        tax = self.tax_sale_a.copy({'name': 'Split test 10', 'amount_type': 'percent', 'amount': 10,
                                    'include_base_amount': False})
        self.assertTrue(self.check(self.invoice(tax_ids=tax)))
        tax.amount_type = 'fixed'
        with self.assertRaises(ValidationError):
            self.check(self.invoice(tax_ids=tax))

    def test_state(self):
        self.move.action_post()
        with self.assertRaises(ValidationError):
            self.check(self.move)
        self.move.button_draft()
        with self.assertRaises(ValidationError):
            self.check(self.move)

    def test_exclusions(self):
        foreign = self.env['res.currency'].with_context(active_test=False).search([('id', '!=', self.env.company.currency_id.id)], limit=1)
        foreign.sudo().active = True
        for move in (self.invoice(move_type='in_invoice'), self.invoice(move_type='out_refund'),
                     self.invoice(currency_id=foreign), self.invoice(0), self.invoice(-1),
                     self.invoice(invoice_origin='SO123'), self._create_invoice(invoice_line_ids=[])):
            with self.subTest(move=move.id), self.assertRaises(ValidationError):
                self.check(move)

    def test_issued_source(self):
        for field, value in [('access_token', 'shared'), ('is_move_sent', True)]:
            with self.subTest(field=field):
                move = self.invoice()
                move.write({field: value})
                with self.assertRaisesRegex(ValidationError, 'delivery or sharing'):
                    self.check(move)

    def test_child(self):
        payer = self.payer(self.split(), self.partner_a)
        child = self.invoice()
        # Seed the future inverse link in this rollback-only fixture.
        models.Model.write(payer.sudo(), {'generated_move_id': child.id})
        with self.assertRaises(ValidationError):
            self.check(child)
