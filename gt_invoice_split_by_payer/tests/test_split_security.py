from odoo.tests import new_test_user
from odoo.exceptions import AccessError, ValidationError
from .common import SplitCase


class TestSplitSecurity(SplitCase):
    def test_unauthorized(self):
        for groups in ('base.group_user', 'base.group_user,gt_invoice_split_by_payer.group_split_manager',
                       'base.group_user,account.group_account_invoice', 'base.group_portal'):
            user = new_test_user(self.env(su=True), login=groups.split('.')[-1], groups=groups)
            with self.assertRaises(AccessError):
                self.Split.with_user(user).create({'source_move_id': self.move.id})
            with self.assertRaises(AccessError):
                self.env['gt.invoice.split.allocation'].with_user(user).search([])

    def test_protection(self):
        split = self.split()
        payer = self.payer(split, self.partner_b)
        for record, values in (
            (split, {'state': 'generated'}), (split, {'source_move_id': self.move.id}),
            (payer, {'generated_move_id': self.move.id}),
            (self.move.sudo(), {'gt_source_split_ids': []}),
            (self.move.invoice_line_ids.sudo(), {'gt_source_allocation_ids': []}),
        ):
            with self.subTest(values=values), self.assertRaises(AccessError):
                record.with_context(skip_security=True, internal=True).write(values)
        with self.assertRaises(AccessError):
            self.Split.with_context(default_state='validated').create({'source_move_id': self.move.id})
        with self.assertRaises(AccessError):
            self.env['gt.invoice.split.allocation'].with_user(self.billing).create({})

    def test_accounting_defaults(self):
        with self.assertRaises(AccessError):
            self.move.sudo().with_context(default_gt_source_split_ids=[]).copy()
        with self.assertRaises(AccessError):
            self.move.sudo().copy({'gt_split_payer_ids': []})
        with self.assertRaises(AccessError):
            self.Split.with_context(default_source_fingerprint='fake').create({'source_move_id': self.move.id})

    def test_company(self):
        split = self.split()
        other = self.env['res.company'].sudo().create({'name': 'Other payer company'})
        partner = self.env['res.partner'].sudo().create({'name': 'Foreign', 'company_id': other.id})
        with self.assertRaises((AccessError, ValidationError)):
            self.payer(split, partner)
        self.billing.sudo().write({'company_ids': [(4, other.id)]})
        hidden = split.with_context(allowed_company_ids=other.ids)
        self.assertEqual(hidden.env.company, other)
        self.assertFalse(hidden.search([('id', '=', split.id)]))
        with self.assertRaises(AccessError):
            hidden.read(['state'])
        with self.assertRaises(AccessError):
            hidden.write({'allocation_mode': 'fixed'})

    def test_source_access(self):
        split = self.split()
        payer = self.payer(split, self.partner_b)
        self.env['ir.access'].sudo().create({
            'name': 'Restrict invoice', 'model_id': self.env['ir.model']._get_id('account.move'),
            'operation': 'crud', 'domain': str([('id', '!=', self.move.id)])})
        for record in (split, payer):
            self.assertFalse(record.search([('id', '=', record.id)]))
            with self.assertRaises(AccessError):
                record.read(['id', 'company_id'])
            with self.assertRaises(AccessError):
                record.write({})

    def test_authorized_manager(self):
        manager = new_test_user(
            self.env(su=True), login='splitmanager',
            groups='base.group_user,account.group_account_manager,gt_invoice_split_by_payer.group_split_manager',
            company_id=self.env.company.id, company_ids=[(6, 0, self.env.company.ids)])
        split = self.split().with_user(manager)
        self.assertEqual(split.read(['state'])[0]['state'], 'draft')
        with self.assertRaises(AccessError):
            split.write({'state': 'reversed'})

    def test_normal_invoice(self):
        self.move.invoice_line_ids.price_unit = 135
        duplicate = self.move.copy()
        duplicate.action_post()
        self.assertEqual(duplicate.state, 'posted')
