from odoo import _, fields, models
from odoo.exceptions import ValidationError

from .account_move import GROUP, canonical
from ..services.allocation_engine import number


class AccountMoveLine(models.Model):
    _name = 'account.move.line'
    _inherit = ['account.move.line', 'gt.split.protected.links']
    _gt_links = {'gt_source_allocation_ids', 'gt_generated_allocation_ids'}

    gt_source_allocation_ids = fields.One2many(
        'gt.invoice.split.allocation', 'source_move_line_id', readonly=True, copy=False, groups=GROUP)
    gt_generated_allocation_ids = fields.One2many(
        'gt.invoice.split.allocation', 'generated_move_line_id', readonly=True, copy=False, groups=GROUP)

    def _gt_check_charge(self):
        product = self.product_id
        if not self.account_id.active or self.account_id.currency_id and self.account_id.currency_id != self.currency_id:
            raise ValidationError(_("Use active income accounts compatible with the invoice currency."))
        if product and (not product.active or product.is_storable or product.type not in ('service', 'consu')):
            raise ValidationError(_("Use service or non-stock charges only."))
        if (number(self.quantity) <= 0 or number(self.price_unit) <= 0
                or number(self.price_subtotal) <= 0 or not 0 <= number(self.discount) < 100
                or self.account_id.account_type not in ('income', 'income_other')):
            raise ValidationError(_("Use positive income lines with discounts below 100 percent."))
        for tax in self.tax_ids:
            parts = tax.invoice_repartition_line_ids.filtered(lambda r: r.repartition_type == 'tax')
            if (any(not account.active or self.company_id not in account.company_ids
                    for account in parts.account_id) or not tax.active or tax.type_tax_use != 'sale' or tax.amount_type != 'percent'
                    or number(tax.amount) < 0 or tax.price_include or tax.include_base_amount
                    or tax.tax_exigibility != 'on_invoice' or len(parts) != 1
                    or number(parts.factor_percent) != 100):
                raise ValidationError(_("Use simple nonnegative, price-excluded percentage sales taxes."))

    def _gt_snapshot_line(self):
        self.ensure_one()
        return canonical({
            'id': self.id, 'type': self.display_type, 'sequence': self.sequence,
            'name': self.name, 'product': self.product_id.id, 'uom': self.product_uom_id.id,
            'quantity': self.quantity, 'unit_price': self.price_unit, 'discount': self.discount,
            'net': self.price_subtotal, 'account': self.account_id.id,
            'analytic': self.analytic_distribution,
            'taxes': [(t.id, t.amount_type, t.amount, t.price_include, t.include_base_amount,
                       t.sequence, sorted(t.invoice_repartition_line_ids.ids))
                      for t in self.tax_ids.sorted('id')],
        })

