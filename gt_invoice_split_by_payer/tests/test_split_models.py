from odoo.modules.module import Manifest
from odoo.exceptions import AccessError, ValidationError
from .common import SplitCase


class TestSplitModels(SplitCase):
    def test_manifest(self):
        manifest = Manifest.for_addon('gt_invoice_split_by_payer')
        for key, expected in {
            'version': '20.0.1.0.0', 'license': 'OPL-1', 'author': 'Golok Technology',
            'price': 69, 'currency': 'USD', 'depends': ['account'], 'installable': True,
        }.items():
            with self.subTest(key=key):
                self.assertEqual(manifest[key], expected)
        self.assertIn('mailto:patelyash.gokul@gmail.com', manifest['description'])

    def test_draft_totals_follow_source(self):
        split = self.split()
        self.assertEqual((split.original_net, split.original_total), (100, 100))
        self.move.invoice_line_ids.price_unit = 125
        self.assertEqual((split.original_net, split.original_total), (125, 125))

    def test_uninstall_protects_history_across_companies(self):
        from .. import uninstall_hook
        from odoo.exceptions import UserError

        self.split()
        other = self.env['res.company'].sudo().create({'name': 'Other billing company'})
        with self.assertRaisesRegex(UserError, 'billing protections'):
            uninstall_hook(self.env(context=dict(self.env.context, allowed_company_ids=other.ids)))

    def test_duplicate_identity(self):
        split = self.split()
        self.payer(split, self.partner_a)
        contact = self.env['res.partner'].create({'name': 'Contact', 'parent_id': self.partner_a.id})
        for partner in (self.partner_a, contact):
            with self.subTest(partner=partner.id), self.assertRaises(ValidationError):
                self.payer(split, partner)

    def test_links(self):
        split = self.split()
        payer = self.payer(split, self.partner_a)
        with self.assertRaises(AccessError):
            payer.write({'company_id': self.env.company.id + 1})
        evidence = self.env['gt.invoice.split.allocation'].sudo().new({
            'payer_id': payer.id, 'split_id': split.id,
            'source_move_line_id': self.invoice().invoice_line_ids.id})
        with self.assertRaises(ValidationError):
            evidence._check_links()

    def test_snapshot(self):
        before = self.move._gt_snapshot()
        self.assertEqual(before, self.move._gt_snapshot())
        self.move.invoice_line_ids.price_unit = 123
        self.assertNotEqual(before[1], self.move._gt_snapshot()[1])

    def test_fixed_precision(self):
        split = self.split()
        split.allocation_mode = 'fixed'
        with self.assertRaises(ValidationError):
            self.payer(split, self.partner_a, percentage=0, requested_amount=55.001)
        self.payer(split, self.partner_a, percentage=0, requested_amount=55)
        self.payer(split, self.partner_b, percentage=0, is_remainder=True)
        self.assertEqual(split.calculate_targets()['gross_targets'], ['55.00', '45.00'])

    def test_draft(self):
        split = self.split()
        self.payer(split, self.partner_a)
        with self.assertRaises(ValidationError):
            split.calculate_targets()
        self.payer(split, self.partner_b)
        self.assertEqual(split.calculate_targets()['gross_targets'], ['50.00', '50.00'])
        self.assertEqual(split.state, 'draft')
        self.assertFalse(split.allocation_ids)
        self.assertFalse(split.source_fingerprint)


