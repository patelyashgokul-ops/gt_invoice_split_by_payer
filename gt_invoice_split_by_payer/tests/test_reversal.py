from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError
from . import test_generation


class TestReversal(test_generation.test_preview.SplitCase):
    wizard = test_generation.TestGeneration.wizard
    validated = test_generation.TestGeneration.validated

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ten = cls.tax_sale_a.copy(dict(name='Reversal ten', amount_type='percent', amount=10,
                                           include_base_amount=False))
        cls.second, cls.third = cls.env['res.partner'].create([dict(name=n) for n in ('Second', 'Third')])
        cls.env.user.sudo().write({'group_ids': [Command.link(cls.env.ref(
            'gt_invoice_split_by_payer.group_split_manager').id)]})

    def batch(self, shares=(33.33, 33.33, None)):
        wizard = self.validated(shares=shares)
        wizard.action_generate()
        split = wizard.split_id.with_env(self.env)
        reverse = self.env['gt.invoice.split.reverse.wizard'].create(dict(
            split_id=split.id, reversal_reason='  Wrong payer  ', confirm_full_batch=True,
            confirm_no_external_issuance=True))
        return split, split.source_move_id, split.payer_ids.generated_move_id, reverse

    def test_cycle(self):
        split, source, children, reverse = self.batch()
        before = split.generation_snapshot
        self.assertFalse(reverse.blocking_message, reverse.blocking_message)
        reverse.action_confirm()
        self.assertEqual((source.state, source.gt_role, split.state), ('draft', False, 'reversed'))
        self.assertEqual(source._gt_snapshot()[0], split.source_snapshot)
        self.assertEqual(children.exists().mapped('state'), ['cancel'] * 3)
        self.assertEqual(split.reversal_reason, 'Wrong payer')
        self.assertEqual(split.reversed_by_id, self.env.user)
        self.assertTrue(split.reversed_at)
        child = children[0]
        self.assertEqual(child.action_gt_details()['res_id'], split.id)
        for fn in (child.button_draft, child.action_post, child._post, child.copy, child.unlink,
                   child.action_gt_split, child.action_register_payment, child.invoice_line_ids.unlink,
                   lambda: child.write(dict(gt_role=False)), lambda: child.invoice_line_ids.write(dict(price_unit=1)),
                   lambda: split.write(dict(state='draft')), lambda: split.allocation_ids.unlink()):
            with self.assertRaises(UserError), self.env.cr.savepoint():
                fn()
        w = self.wizard(source)
        w.billing_responsibility_confirmed = True
        w.action_validate()
        w.action_generate()
        reverse.reversal_reason = 'Replay'
        reverse.action_confirm()
        self.assertEqual(split.reversal_reason, 'Wrong payer')
        self.assertEqual(split.generation_snapshot, before)
        self.assertEqual(source.state, 'cancel')
        self.assertEqual(len(source.gt_source_split_ids), 2)

    def test_atomic(self):
        split, source, children, reverse = self.batch((50, 50))
        cls = type(source)
        cancel = cls.button_cancel
        for target in children:
            def fail(move):
                cancel(move)
                if move == target:
                    raise UserError('Injected')
            with patch.object(cls, 'button_cancel', fail), self.assertRaisesRegex(UserError, 'Injected'):
                reverse.action_confirm()
            self.assertEqual(children.mapped('state'), ['draft', 'draft'])
            self.assertEqual(source.gt_role, 'source')
            self.assertFalse(split.reversed_at)
        for method in ('button_draft', '_gt_check_source'):
            with patch.object(cls, method, side_effect=UserError('Injected')), self.assertRaisesRegex(UserError, 'Injected'):
                reverse.action_confirm()
            self.assertEqual(split.state, 'generated')
            self.assertEqual(source.state, 'cancel')
            self.assertFalse(split.reversal_reason)
        reverse.action_confirm()
        source.invoice_line_ids.price_unit = 400
        source.action_post()
        self.assertEqual(split.original_total, 330)

    def test_delivery(self):
        split, source, children, reverse = self.batch()
        child = children[0]
        report = self.env['ir.actions.report']
        for fn in (child._portal_ensure_token, child.action_print_pdf, child.action_move_download_all,
                   child.action_invoice_download_pdf, child.action_invoice_sent,
                   lambda: child.write(dict(access_token='key')),
                   lambda: child.write(dict(posted_before=False)),
                   lambda: report._render_qweb_pdf('account.account_invoices', child.ids),
                   lambda: report._render_qweb_html('account.account_invoices', child.ids),
                   lambda: self.env['mail.mail'].sudo().create(dict(model='account.move', res_id=child.id,
                         subject='Draft', email_to='example@example.invalid'))):
            with self.assertRaises(UserError), self.env.cr.savepoint():
                fn()
        child.action_post()
        self.assertTrue(child.posted_before)
        self.assertTrue(child._portal_ensure_token())
        self.assertTrue(report._render_qweb_html('account.account_invoices', child.ids)[0])
        with self.assertRaises(UserError):
            reverse.action_confirm()
        self.assertEqual(source.gt_role, 'source')
        self.assertEqual(children.mapped('state'), ['posted', 'draft', 'draft'])

    def test_authority(self):
        split, source, children, reverse = self.batch()
        for fn in (split.with_user(self.billing).action_reverse_split,
                   reverse.with_user(self.billing).with_context(skip_checks=True).action_confirm,
                   lambda: split.write(dict(reversed_at=False)),
                   lambda: source.write(dict(gt_revision=1))):
            with self.assertRaises(AccessError):
                fn()
        for key, value in [('reversal_reason', '  '), ('confirm_full_batch', False),
                           ('confirm_no_external_issuance', False)]:
            old = reverse[key]
            reverse[key] = value
            with self.assertRaises(UserError):
                reverse.action_confirm()
            reverse[key] = old
        self.ten.amount = 12
        with self.assertRaises(UserError):
            reverse.action_confirm()
        self.assertEqual(source.state, 'cancel')

