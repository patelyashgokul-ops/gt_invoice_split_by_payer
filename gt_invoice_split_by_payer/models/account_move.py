import hashlib
import json

from odoo import _, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..services.allocation_engine import number

GROUP = 'gt_invoice_split_by_payer.group_split_user'


def linked(record, names):
    return any(record[name] for name in names if name in record._fields)


def canonical(value):
    if isinstance(value, float):
        return format(number(value).normalize(), 'f') if value else '0'
    if isinstance(value, dict):
        return {str(k): canonical(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [canonical(v) for v in value]
    return value


class ProtectedLinks(models.AbstractModel):
    _name = 'gt.split.protected.links'
    _description = 'Read-only accounting links'
    _gt_links = frozenset()

    def _add_missing_default_values(self, values):
        result = super()._add_missing_default_values(values)
        if self._gt_links.intersection(result):
            raise AccessError(_("Split links are maintained by the split workflow."))
        return result

    def write(self, vals):
        if self._gt_links.intersection(vals):
            raise AccessError(_("Split links are maintained by the split workflow."))
        return super().write(vals)


class AccountMove(models.Model):
    _name = 'account.move'
    _inherit = ['account.move', 'gt.split.protected.links']
    _gt_links = {'gt_source_split_ids', 'gt_split_payer_ids'}

    gt_source_split_ids = fields.One2many(
        'gt.invoice.split', 'source_move_id', readonly=True, copy=False, groups=GROUP)
    gt_split_payer_ids = fields.One2many(
        'gt.invoice.split.payer', 'generated_move_id', readonly=True, copy=False, groups=GROUP)

    def _gt_has_split_link(self):
        # A payer invoice can be readable when its source is hidden. Check
        # existence only, after authorization. Never expose the hidden record.
        self.check_access('read')
        consumed = self.env['gt.invoice.split'].sudo().search_count([
            ('source_move_id', '=', self.id), ('state', '=', 'generated'),
        ], limit=1)
        generated = self.env['gt.invoice.split.payer'].sudo().search_count([
            ('generated_move_id', '=', self.id),
        ], limit=1)
        self.check_access('read')
        return bool(consumed or generated)

    def _gt_check_provenance(self):
        """Reject unreviewed document integrations even when links are hidden."""
        country = (self.country_code or '').lower()
        for model in (self, self.line_ids):
            for name, field in model._fields.items():
                if country and name.startswith(f'l10n_{country}_') and field.store:
                    raise ValidationError(_("This invoice localization requires a compatibility review."))
                if not field.relational:
                    continue
                if field.comodel_name.startswith('sale.subscription'):
                    raise ValidationError(_("Subscription billing integrations require a compatibility review."))
                # Also catch non-standard integration field names.
                if field.comodel_name in {
                    'sale.order', 'sale.order.line', 'stock.move', 'stock.picking',
                    'pos.order', 'pos.order.line', 'purchase.order', 'purchase.order.line',
                    'hr.expense', 'repair.order',
                } and field.store and model.with_context(active_test=False).mapped(name):
                    raise ValidationError(_("This invoice has a commercial document link (%s).", name))
        if self.auto_post != 'no' or linked(self.with_context(active_test=False), (
            'invoice_origin', 'auto_post_origin_id', 'reversed_entry_id', 'origin_payment_id',
            'import_source_attachment_id', 'invoice_source_email', 'pos_order_ids',
            'stock_move_ids', 'subscription_id', 'sale_order_id', 'purchase_id',
            'expense_ids', 'repair_order_id', 'reversed_pos_order_id', 'ubl_cii_xml_id',
            'debit_origin_id', 'statement_line_id', 'edi_document_ids',
        )) or linked(self.journal_id, ('edi_format_ids',)):
            raise ValidationError(_("Use a standalone manual invoice without document links, EDI or auto-posting."))

    def _gt_check_source(self, company):
        self.ensure_one()
        if not self.exists():
            raise ValidationError(_("The source invoice no longer exists."))
        self.check_access('read')
        self.check_access('write')
        if self.company_id != company or company not in self.env.companies:
            raise ValidationError(_("Select an invoice in the split company."))
        if self.move_type != 'out_invoice' or self.state != 'draft' or self.posted_before:
            raise ValidationError(_("Choose a draft customer invoice that has never been posted."))
        if not self.partner_id or self.currency_id != company.currency_id:
            raise ValidationError(_("A customer and the company currency are required."))
        self.partner_id.check_access('read')
        self._gt_check_provenance()
        if self.is_move_sent or self.access_token or self.sending_data or self.invoice_pdf_report_id:
            raise ValidationError(_("Choose an invoice without prior delivery or sharing evidence."))
        if self.invoice_cash_rounding_id or self.invoice_payment_term_id.early_discount:
            raise ValidationError(_("Cash rounding and early payment discounts are unsupported."))
        if self._gt_has_split_link():
            raise ValidationError(_("Generated and consumed invoices cannot be split."))
        if number(self.amount_total) <= 0 or number(self.amount_tax) < 0:
            raise ValidationError(_("The invoice requires a positive total and nonnegative tax."))
        lines = self.line_ids
        lines.check_access('read')
        charges = lines.filtered(lambda line: line.display_type == 'product').sorted('id')
        if not charges or set(lines.mapped('display_type')) - {
            'product', 'line_section', 'line_subsection', 'line_note', 'tax', 'payment_term',
        }:
            raise ValidationError(_("Use ordinary invoice charges without special accounting lines."))
        for line in lines:
            if linked(line.with_context(active_test=False), ('sale_line_ids', 'stock_move_id', 'is_downpayment',
                             'purchase_line_id', 'subscription_id', 'pos_order_line_id',
                             'expense_id', 'repair_order_id')):
                raise ValidationError(_("Document-generated lines and down payments are unsupported."))
        if len(charges) > 100:
            raise ValidationError(_("Split at most 100 financial charges per invoice."))
        if not self.journal_id.active or self.journal_id.type != "sale":
            raise ValidationError(_("Choose an active sales journal."))
        for line in charges:
            line._gt_check_charge()
        if self.currency_id.compare_amounts(sum(charges.mapped('price_subtotal')), self.amount_untaxed):
            raise ValidationError(_("Charge subtotals do not reconcile with the untaxed invoice amount."))
        return charges

    def _gt_snapshot(self):
        self.ensure_one()
        self.check_access('read')
        lines = self.invoice_line_ids.sorted('id')
        lines.check_access('read')
        data = canonical({
            'id': self.id, 'company': self.company_id.id, 'currency': self.currency_id.id,
            'rounding': self.currency_id.rounding, 'customer': self.partner_id.id,
            'shipping': self.partner_shipping_id.id, 'journal': self.journal_id.id,
            'invoice_date': fields.Date.to_string(self.invoice_date),
            'date': fields.Date.to_string(self.date),
            'due': fields.Date.to_string(self.invoice_date_due),
            'fiscal_position': self.fiscal_position_id.id,
            'term': self.invoice_payment_term_id.id,
            'untaxed': self.amount_untaxed, 'tax': self.amount_tax, 'gross': self.amount_total,
            'lines': [line._gt_snapshot_line() for line in lines],
        })
        payload = json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False)
        return data, hashlib.sha256(payload.encode()).hexdigest()


