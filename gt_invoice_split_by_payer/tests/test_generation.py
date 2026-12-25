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

    def test_register_refreshes_after_generation(self):
        wizard = self.validated()
        split = wizard.split_id
        payers = split.payer_ids
        self.assertEqual((split.generated_count, split.actual_gross), (0, 0))
        self.assertEqual(payers.mapped('generated_total'), [0, 0, 0])
        wizard.action_generate()
        self.assertEqual((split.generated_count, split.actual_gross), (3, 330))
        self.assertEqual(payers.mapped('generated_total'), [109.99, 109.99, 110.02])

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
            self.assertEqual(moves[0].amount_residual, 69.99 if amount == 40 else 0)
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
            def measure(label, operation):
                start = time.perf_counter()
                operation()
                logging.getLogger(__name__).info('%s %d x %d in %.3fs', label, count, size,
                                                 time.perf_counter() - start)

            measure('Preview', w.action_preview)
            w.billing_responsibility_confirmed = True
            measure('Validate', w.action_validate)
            measure('Generated', w.action_generate)
            self.assertEqual(len(w.split_id.allocation_ids), count * size)
            measure('Register', lambda: self.Split.search_read([], ['reference', 'state', 'actual_gross', 'delta_total'], limit=80))
            self.env.user.sudo().write(dict(group_ids=[Command.link(self.env.ref(
                'gt_invoice_split_by_payer.group_split_manager').id)]))
            reverse = self.env['gt.invoice.split.reverse.wizard'].create(dict(
                split_id=w.split_id.id, reversal_reason='Correct batch', confirm_full_batch=True,
                confirm_no_external_issuance=True))
            measure('Eligibility', reverse.split_id._check_reversal)
            measure('Reversed', reverse.action_confirm)
            self.assertEqual(move.state, 'draft')
            self.assertEqual(len(w.split_id.allocation_ids), count * size)

    def test_company_context(self):
        data = self.setup_other_company()
        company = data['company']
        move = self.env['account.move'].with_company(company).create(dict(
            partner_id=self.third.id, move_type='out_invoice',
            invoice_line_ids=[Command.create(dict(name='Job', price_unit=100, quantity=1,
                account_id=data['default_account_revenue'].id, tax_ids=[Command.clear()]))]))
        with self.assertRaises(AccessError):
            move.with_user(self.billing).with_context(allowed_company_ids=self.env.company.ids).action_gt_split()
        self.billing.sudo().company_ids = [Command.link(company.id)]
        ctx = dict(allowed_company_ids=[self.env.company.id, company.id])
        w = self.Split.env['gt.invoice.split.wizard'].with_context(**ctx).create(dict(
            source_move_id=move.id, payer_line_ids=[Command.create(dict(partner_id=p.id, percentage=50))
                                                   for p in (self.partner_a, self.second)]))
        w.action_preview()
        self.assertEqual(w.preview_state, 'valid', w.validation_message)
        w.billing_responsibility_confirmed = True
        w.action_validate()
        w.action_generate()
        children = w.split_id.payer_ids.generated_move_id
        self.assertEqual(children.company_id, company)
        self.assertEqual(children[1].line_ids.filtered(lambda l: l.display_type == 'payment_term').account_id,
                         self.second.with_company(company).property_account_receivable_id)
        with self.assertRaises(AccessError):
            w.split_id.with_context(allowed_company_ids=self.env.company.ids).action_children()

    def test_hidden_child(self):
        w = self.validated()
        w.action_generate()
        split = w.split_id
        child = split.payer_ids[0].generated_move_id
        self.env['ir.access'].sudo().create({
            'name': 'Restrict payer invoice', 'model_id': self.env['ir.model']._get_id('account.move'),
            'operation': 'crud', 'domain': str([('id', '!=', child.id)])})
        with self.assertRaises(AccessError):
            split.read(['generation_snapshot'])
        with self.assertRaises(AccessError):
            w.source_move_id.action_gt_children()

    def test_multiple_intents(self):
        w = self.validated()
        other = self.wizard(w.source_move_id)
        other.billing_responsibility_confirmed = True
        other.action_validate()
        w.action_generate()
        with self.assertRaises(ValidationError):
            other.action_generate()
        self.assertEqual(other.split_id.state, 'validated')
        self.assertFalse(other.split_id.payer_ids.generated_move_id)

    def test_actual_drift(self):
        w = self.validated()
        cls = type(w.source_move_id)
        create = cls.create
        for change in (dict(price_unit=90), dict(tax_ids=[Command.clear()])):
            def alter(model, vals):
                child = create(model, vals)
                child.invoice_line_ids.write(change)
                return child
            with patch.object(cls, 'create', alter), self.assertRaises(ValidationError):
                w.action_generate()
            self.assertEqual(w.source_move_id.state, 'draft')
            self.assertFalse(w.split_id.payer_ids.generated_move_id)

    def test_link_and_state_rollback(self):
        w = self.validated()
        cls = type(w.source_move_id)
        mark = cls._gt_mark
        def after_cancel(move, role):
            mark(move, role)
            if role == 'source':
                raise ValidationError('after cancellation')
        with patch.object(cls, '_gt_mark', after_cancel), self.assertRaisesRegex(ValidationError, 'after cancellation'):
            w.action_generate()
        self.assertFalse(w.source_move_id.gt_role)
        self.assertEqual(w.source_move_id.state, 'draft')
        with patch.object(cls, 'action_gt_details', side_effect=ValidationError('return action')), self.assertRaisesRegex(
                ValidationError, 'return action'):
            w.action_generate()
        self.assertFalse(w.source_move_id.gt_role)
        self.assertFalse(w.split_id.generation_snapshot)
        self.assertEqual(w.split_id.state, 'validated')
        self.assertFalse(w.split_id.allocation_ids)
        w.action_generate()

    def test_integrity_matrix(self):
        w = self.validated()
        source = w.source_move_id
        attachment = self.env['ir.attachment'].create(dict(name='Private', raw=b'private',
            res_model='account.move', res_id=source.id))
        w.with_context(skip_security=True, default_partner_id=self.third.id).action_generate()
        children = w.split_id.payer_ids.generated_move_id
        child = children[0]
        self.assertNotEqual(child.partner_id, self.third)
        self.assertEqual(attachment.res_id, source.id)
        self.assertFalse(attachment.search_count([('res_model','=','account.move'),
            ('res_id','in',children.ids), ('name','=','Private')]))
        self.assertFalse(any(children.mapped('name')))
        for record, changes in (
            (child, dict(partner_id=self.third.id, company_id=False, currency_id=False, fiscal_position_id=False,
                         invoice_payment_term_id=False, amount_total=42)),
            (child.invoice_line_ids, dict(quantity=5, discount=6, account_id=False,
                 tax_ids=[Command.clear()], analytic_distribution=False, move_id=source.id)),
            (w.split_id, dict(state='reversed', generation_snapshot={}, generated_by_id=False)),
            (w.split_id.payer_ids[0], dict(generated_move_id=False, partner_id=self.third.id)),
        ):
            for field, value in changes.items():
                with self.subTest(field=field), self.assertRaises((AccessError, ValidationError)):
                    record.with_context(internal=True, _gt_evidence=True).write({field: value})
        with self.assertRaises(ValidationError):
            child.invoice_line_ids.copy(dict(move_id=child.id))
        with self.assertRaises(AccessError):
            child.with_env(self.env).action_gt_original()
        child.message_post(body='Internal review', subtype_xmlid='mail.mt_note')
        child.with_env(self.env).action_post()
        self.assertTrue(child.name)
        self.assertEqual(set(children[1:].mapped('state')), {'draft'})


class TestGenerationSecurity(test_preview.SplitCase):
    wizard = test_preview.TestPreview.wizard
    validated = TestGeneration.validated

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ten = cls.tax_sale_a.copy(dict(name='Security ten', amount_type='percent', amount=10,
                                           include_base_amount=False))
        cls.second, cls.third = cls.env['res.partner'].create([dict(name=n) for n in ('Second', 'Third')])

    def test_access_revocation(self):
        w = self.validated()
        for model, operation, domain in [
            ('account.move', 'c', [('id', '=', 0)]),
            ('account.move', 'u', [('id', '!=', w.source_move_id.id)]),
            ('account.move', 'r', [('id', '!=', w.source_move_id.id)]),
            ('res.partner', 'r', [('id', '!=', self.second.id)]),
        ]:
            with self.subTest(model=model, operation=operation):
                rule = self.env['ir.access'].sudo().create(dict(name='Revoked',
                    model_id=self.env['ir.model']._get_id(model), operation=operation, domain=str(domain)))
                try:
                    with self.assertRaises(AccessError):
                        w.action_generate()
                finally:
                    rule.unlink()
                self.assertFalse(w.source_move_id.gt_role)
                self.assertFalse(w.split_id.payer_ids.generated_move_id)
        w.action_generate()

    def test_fiscal_and_sync(self):
        fp = self.env['account.fiscal.position'].create({'name': 'Compatible'})
        self.ten.fiscal_position_ids = [Command.link(fp.id)]
        self.second.property_account_position_id = fp
        w = self.validated()
        with patch.object(type(w.source_move_id), '_sync_tax_lines', side_effect=ValidationError('tax sync')):
            with self.assertRaisesRegex(ValidationError, 'tax sync'):
                w.action_generate()
        self.assertFalse(w.split_id.payer_ids.generated_move_id)
        w.action_generate()
        child = w.split_id.payer_ids[1].generated_move_id
        self.assertEqual(child.fiscal_position_id, fp)
        child.with_env(self.env).action_post()
        self.assertEqual(child.state, 'posted')

    def test_second_creation_rollback(self):
        w = self.validated()
        cls = type(w.source_move_id)
        create = cls.create
        created = []
        def fail(model, vals):
            if created:
                raise ValidationError('after first')
            child = create(model, vals)
            created.append(child)
            return child
        with patch.object(cls, 'create', fail), self.assertRaisesRegex(ValidationError, 'after first'):
            w.action_generate()
        self.assertFalse(created[0].exists())
        self.assertFalse(w.split_id.payer_ids.generated_move_id)
        self.assertEqual(w.source_move_id.state, 'draft')

    def test_uniqueness(self):
        from psycopg2.errors import UniqueViolation
        from odoo.tools import mute_logger
        w = self.validated()
        other = self.wizard(w.source_move_id)
        other.billing_responsibility_confirmed = True
        other.action_validate()
        w.action_generate()
        with mute_logger('odoo.sql_db'), self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self.env.cr.execute("UPDATE gt_invoice_split SET state='generated' WHERE id=%s", [other.split_id.id])
        self.assertEqual(other.split_id.state, 'validated')

    def test_installments(self):
        self.second.property_payment_term_id = self.env.ref('account.account_payment_term_advance_60days')
        w = self.validated(1000, (440, 385, None), 'fixed')
        w.action_generate()
        child = w.split_id.payer_ids[1].generated_move_id
        terms = child.line_ids.filtered(lambda l: l.display_type == 'payment_term').sorted('date_maturity')
        self.assertEqual(terms.mapped('balance'), [115.5, 269.5])
        self.assertEqual((terms[1].date_maturity - terms[0].date_maturity).days, 60)
        self.assertEqual(child.invoice_date_due, terms[1].date_maturity)
        child.with_env(self.env).action_post()
        self.assertEqual(child.amount_residual, 385)

    def test_increment(self):
        currency = self.env['res.currency'].sudo().create(dict(name='XPG', symbol='X', rounding=.05))
        data = self.setup_other_company(currency_id=currency.id)
        company = data['company']
        self.billing.sudo().company_ids = [Command.link(company.id)]
        move = self.env['account.move'].with_company(company).create(dict(
            partner_id=self.third.id, move_type='out_invoice', currency_id=currency.id,
            invoice_line_ids=[Command.create(dict(name='Job', price_unit=100.05, quantity=1,
                account_id=data['default_account_revenue'].id, tax_ids=[Command.clear()]))]))
        w = self.Split.env['gt.invoice.split.wizard'].with_context(allowed_company_ids=company.ids).create(dict(
            source_move_id=move.id, allocation_mode='fixed', payer_line_ids=[
                Command.create(dict(partner_id=self.partner_a.id, requested_amount=44.05)),
                Command.create(dict(partner_id=self.second.id, is_remainder=True))]))
        w.action_preview()
        self.assertEqual(w.preview_state, 'valid', w.validation_message)
        w.billing_responsibility_confirmed = True
        w.action_validate()
        w.action_generate()
        self.assertEqual(w.split_id.payer_ids.generated_move_id.mapped('amount_total'), [44.05, 56])
