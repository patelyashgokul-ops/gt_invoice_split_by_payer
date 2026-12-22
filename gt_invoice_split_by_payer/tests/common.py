from odoo.tests import new_test_user
from odoo.addons.account.tests.common import AccountTestInvoicingCommon


class SplitCase(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.billing = new_test_user(
            cls.env(su=True), login='splitbilling',
            groups='base.group_user,account.group_account_invoice,gt_invoice_split_by_payer.group_split_user',
            company_id=cls.env.company.id, company_ids=[(6, 0, cls.env.company.ids)])
        cls.Split = cls.env['gt.invoice.split'].with_user(cls.billing)
        cls.Payer = cls.env['gt.invoice.split.payer'].with_user(cls.billing)
        cls.move = cls.invoice()

    @classmethod
    def invoice(cls, amount=100, **kwargs):
        kwargs.setdefault('tax_ids', cls.env['account.tax'])
        return cls._create_invoice_one_line(
            price_unit=amount, name='Service', account_id=cls.company_data['default_account_revenue'],
            **kwargs)

    def split(self):
        return self.Split.create({'source_move_id': self.move.id})

    def payer(self, split, partner, **kwargs):
        return self.Payer.create({'split_id': split.id, 'partner_id': partner.id,
                                  'percentage': 50, **kwargs})
