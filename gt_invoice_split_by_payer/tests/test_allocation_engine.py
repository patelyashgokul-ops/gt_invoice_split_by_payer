from decimal import Decimal as D
from odoo.tests.common import BaseCase

from odoo.exceptions import ValidationError
from ..services.allocation_engine import Share, allocate

REST = Share(is_remainder=True)


def percent(*values, total=100, lines=None, step='0.01'):
    return allocate('percentage', total, lines or [total],
                    [REST if v is None else Share(v) for v in values], step)


def fixed(*values):
    return allocate('fixed', 1000, [1000],
                    [REST if v is None else Share(requested_amount=v) for v in values], '.01')


class TestAllocation(BaseCase):
    def test_targets(self):
        self.assertEqual(percent(50, 50).gross_targets, (50, 50))
        self.assertEqual(percent(20, 30, 50).gross_targets, (20, 30, 50))
        self.assertEqual(percent('33.33', '33.33', None).gross_targets,
                         (D('33.33'), D('33.33'), D('33.34')))
        for last in (250, None):
            self.assertEqual(fixed(400, 350, last).gross_targets, (400, 350, 250))

    def test_tax_is_not_inferred(self):
        plan = percent('33.33', '33.33', None, total=330, lines=[300])
        self.assertEqual(plan.preliminary_net, (D('99.99'), D('99.99'), D('100.02')))
        self.assertEqual(plan.gross_targets, (D('109.99'), D('109.99'), D('110.02')))
        # 10% on .12 rounds to .01, whereas two .06 charges each round to .01.
        plan = percent(50, 50, total='.13', lines=['.12'])
        self.assertEqual(plan.preliminary_net, (D('.06'), D('.06')))
        self.assertNotEqual(sum(plan.gross_targets), D('.14'))
        self.assertFalse(hasattr(plan, 'tax'))

    def test_invalid(self):
        for function, cases in (
            (percent, [(60, 41), (10, 10), (-10, 110), (0, 100), (100, None),
                       (None, None), ('NaN', None), ('Infinity', None), ('0.00001', None),
                       (50,), tuple([1] * 51)]),
            (fixed, [(501, 500), (300, 400), (0, None), (-1, None), (1.001, None),
                     ('-Infinity', None), (1001, None)]),
        ):
            for values in cases:
                with self.subTest(values=values), self.assertRaises(ValidationError):
                    function(*values)
        with self.assertRaises(ValidationError):
            percent(33, 33, None, total='.01')
        with self.assertRaises(ValidationError):
            allocate('fixed', 10, [10], [Share(10, 5), REST], '.01')
        with self.assertRaises(ValidationError):
            allocate('invalid', 10, [10], [Share(10), REST], '.01')

    def test_increments_and_ties(self):
        for step, total, first in [('.01', '1.01', '.51'), ('1', '1000', '500'),
                                   ('.001', '1.003', '.502'), ('.05', '1.05', '.55'),
                                   ('.01', '999999999999999999.99', '500000000000000000')]:
            with self.subTest(step=step):
                plan = percent(50, 50, total=total, step=step)
                self.assertEqual(plan.gross_targets[0], D(first))
                self.assertEqual(sum(plan.gross_targets), D(total))
                self.assertTrue(all(v % D(step) == 0 for v in plan.gross_targets))
                self.assertEqual(percent(50, None, total=total, step=step).gross_targets[1], D(first))

    def test_rows_and_columns(self):
        lines = list(map(D, ['.01', '.01', '2.23', '3.75', '94']))
        plan = percent(33, 33, None, lines=lines)
        self.assertEqual(plan, percent(33, 33, None, lines=lines))
        self.assertEqual(list(map(sum, plan.net_rows)), lines)
        self.assertEqual(tuple(map(sum, zip(*plan.net_rows))), plan.preliminary_net)
        self.assertEqual(sum(plan.preliminary_net), 100)
