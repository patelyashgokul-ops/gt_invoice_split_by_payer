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
                   lambda: child._get_invoice_legal_documents('ubl', True),
                   lambda: child._get_invoice_legal_documents('pdf', True),
                   lambda: child._get_invoice_legal_documents_all(True),
                   child._get_move_zip_export_docs, child.preview_invoice,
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
        self.assertTrue(child.action_send_and_print())
        queued = self.env['mail.mail'].sudo().create(dict(model='account.move', res_id=child.id,
            subject='Posted invoice', email_to='example@example.invalid'))
        self.assertEqual(queued.state, 'outgoing')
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


    def test_register_and_legacy(self):
        from ..models.invoice_split import SplitAccess
        split, source, children, reverse = self.batch()
        self.assertEqual(source.gt_history_count, 1)
        self.assertEqual(source.action_gt_history()['res_id'], split.id)
        self.assertEqual(split.action_original()['res_id'], source.id)
        self.assertEqual(split.action_children()['domain'], [('id', 'in', children.ids)])
        domain = [('reference', '=', split.reference), ('state', '=', 'generated'),
                  ('payer_ids.partner_id', '=', self.second.id)]
        self.assertEqual(split.search(domain), split)
        self.assertEqual(split._read_group(domain, ['company_id'], ['__count']), [(source.company_id, 1)])
        self.assertEqual(split.payer_ids.mapped('generated_total'), [109.99, 109.99, 110.02])
        self.assertEqual(split.delta_total, 0)
        # Reproduce earlier evidence without introducing a public migration path.
        super(SplitAccess, split).write({'generation_snapshot': dict(split.generation_snapshot, version=3)})
        with self.assertRaisesRegex(UserError, 'unknown'):
            reverse.action_confirm()
        self.assertEqual(source.state, 'cancel')

    def test_dependencies(self):
        split, source, children, reverse = self.batch()
        child = children[0]
        for field, value in [('posted_before', True), ('is_move_sent', True),
                             ('payment_state', 'paid'), ('access_token', 'synthetic')]:
            with self.subTest(field=field), self.assertRaises(UserError), self.env.cr.savepoint():
                # Simulate legacy evidence outside the protected public write path.
                from ..models.lifecycle import Move
                super(Move, child).write({field: value})
                self.assertEqual(child[field], value)
                reverse.action_confirm()
        child.action_post()
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=child.ids).create(dict(amount=40))._create_payments()
        with self.assertRaises(UserError):
            reverse.action_confirm()
        self.assertEqual(child.amount_residual, 69.99)
        self.assertEqual(source.state, 'cancel')
        self.assertTrue(child.line_ids.matched_credit_ids)
        self.assertEqual(split.actual_gross, 330)
        self.assertEqual(child._reverse_moves().move_type, 'out_refund')
        self.assertEqual(source.gt_role, 'source')

    def test_split_visibility(self):
        from odoo.tests import new_test_user
        split, source, children, reverse = self.batch()
        other = new_test_user(self.env(su=True), login='other_manager',
            groups='base.group_user,gt_invoice_split_by_payer.group_split_manager',
            company_id=self.env.company.id, company_ids=[Command.set(self.env.company.ids)])
        with self.assertRaises(AccessError):
            split.with_user(other).action_reverse_split()
        other.sudo().write(dict(group_ids=[Command.link(self.env.ref('account.group_account_invoice').id)]))
        with self.assertRaises(AccessError):
            reverse.with_user(other).action_confirm()
        self.env['ir.access'].sudo().create({
            'name': 'Hidden child', 'model_id': self.env['ir.model']._get_id('account.move'),
            'operation': 'crud', 'domain': str([('id', '!=', children[1].id)])})
        with self.assertRaises(AccessError):
            reverse.action_confirm()
        self.assertFalse(split.search([('id', '=', split.id)]))
        self.assertFalse(source.gt_history_count)
