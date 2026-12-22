"""Read-only financial contract. All amounts in the search are integer increments."""
import hashlib
import json
from collections import Counter
from itertools import islice

from odoo import Command, fields
from odoo.tools.translate import LazyTranslate

from odoo.exceptions import ValidationError
from odoo.tools import float_round

from .allocation_engine import allocate, number, units, Share
from ..models.account_move import canonical

_ = LazyTranslate(__name__)


def digest(data):
    return hashlib.sha256(json.dumps(canonical(data), sort_keys=True, allow_nan=False,
                                     separators=(',', ':')).encode()).hexdigest()


def partner_check(partner, company):
    partner.check_access('read')
    if not partner or not partner.active or (partner.company_id and partner.company_id != company):
        raise ValidationError(_("Choose active billing contacts in the invoice company."))


def configuration(move, payer, charges):
    company = move.company_id
    partner_check(payer, company)
    payer = payer.with_company(company)
    commercial = payer.commercial_partner_id
    partner_check(commercial, company)
    addresses = payer.address_get(['invoice', 'delivery'])
    invoice = payer.browse(addresses['invoice'])
    shipping = payer.browse(addresses['delivery'])
    for contact in (invoice, shipping):
        partner_check(contact, company)
        if contact.commercial_partner_id != commercial:
            raise ValidationError(_("Check the billing and shipping addresses for %s.", payer.display_name))
    fp = move.env['account.fiscal.position']._get_fiscal_position(invoice, delivery=shipping)
    term = invoice.property_payment_term_id
    receivable = commercial.property_account_receivable_id
    if receivable and fp:
        receivable = fp.map_account(receivable)
    if (not receivable or not receivable.active or receivable.account_type != 'asset_receivable'
            or company not in receivable.company_ids or not receivable.reconcile
            or receivable.currency_id and receivable.currency_id != move.currency_id
            or term and (not term.active or term.early_discount or term.company_id and term.company_id != company)
            or fp and (not fp.active or fp.company_id != company)):
        raise ValidationError(_("Check receivable, fiscal position and ordinary payment terms for %s.", payer.display_name))
    config = dict(move_type='out_invoice', company_id=company.id, currency_id=move.currency_id.id,
                  journal_id=move.journal_id.id, partner_id=invoice.id, partner_shipping_id=shipping.id,
                  invoice_date=fields.Date.to_string(move.invoice_date), date=fields.Date.to_string(move.date),
                  fiscal_position_id=fp.id, invoice_payment_term_id=term.id)
    mappings = {}
    for line in charges:
        account = line.account_id
        taxes = line.tax_ids
        if line.product_id:
            template = line.product_id.product_tmpl_id
            account = template.get_product_accounts(fiscal_pos=fp)['income'] or fp.map_account(account)
            defaults = line.product_id.taxes_id._filter_taxes_by_company(company)
            taxes = defaults or account.tax_ids.filtered(lambda t: t.type_tax_use == 'sale')
        elif move.fiscal_position_id != fp and move.fiscal_position_id and (
                move.fiscal_position_id.account_map or move.fiscal_position_id.tax_map):
            raise ValidationError(_("%s / %s: manual source mapping is ambiguous. Use a product with tax defaults.",
                                    payer.display_name, line.name))
        elif fp:
            account = fp.map_account(account)
        effective = fp.map_tax(taxes)
        effective.check_access('read')
        account.check_access('read')
        if account != line.account_id or set(effective.ids) != set(line.tax_ids.ids):
            raise ValidationError(_("%s / %s: expected account %s and taxes %s. Payer maps to %s and %s. "
                                    "Review fiscal position and product defaults.",
                                    payer.display_name, line.name, line.account_id.display_name,
                                    ', '.join(line.tax_ids.mapped('name')) or '—', account.display_name,
                                    ', '.join(effective.mapped('name')) or '—'))
        mappings[line.id] = (account.id, sorted(effective.ids))
    return dict(invoice=config, commercial=commercial.id, receivable=receivable.id, mappings=mappings,
                terms=[(r.value, r.value_amount, r.delay_type, r.days_next_month, r.nb_days)
                       for r in term.line_ids.sorted('id')])


def tax_definition(t):
    return [t.id, t.tax_group_id.id, t.amount, t.sequence, t.is_base_affected, t.analytic,
            t.tax_exigibility, t.amount_type, t.price_include, t.include_base_amount,
            [(r.id, r.repartition_type, r.factor_percent, r.account_id.id,
              sorted(r.tag_ids.ids), r.use_in_tax_closing) for r in t.invoice_repartition_line_ids.sorted('id')]]


def native(move, money):
    tax = move.env['account.tax']
    bases, stored = move._get_rounded_base_and_tax_lines(round_from_tax_lines=False)
    company = move.company_id
    tax._add_accounting_data_in_base_lines_tax_details(bases, company)
    summary = tax._get_tax_totals_summary(bases, move.currency_id, company)
    accounting = tax._prepare_tax_lines(bases, company)
    buckets = Counter()
    for row in accounting['tax_lines_to_add']:
        key = json.dumps([row['tax_repartition_line_id'], row['account_id'], sorted(row['tax_tag_ids'][0][2]),
                          row['analytic_distribution'] or {}], sort_keys=True)
        buckets[key] -= money(row['amount_currency'])
    if move.id:
        actual = Counter()
        for row in stored:
            key = json.dumps([row['tax_repartition_line_id'].id, row['account_id'].id,
                              sorted(row['tax_tag_ids'].ids), row['analytic_distribution'] or {}], sort_keys=True)
            actual[key] -= money(row['amount_currency'])
        if actual != buckets:
            raise ValidationError(_("Source tax entries differ from native calculation. Review accounts, tags and amounts."))
    for subtotal in summary['subtotals']:
        for group in subtotal['tax_groups']:
            buckets[f"group:{group['id']}"] += money(group['tax_amount_currency'])
    totals = [money(summary[k + '_amount_currency']) for k in ('base', 'tax', 'total')]
    rows = [(money(-vals['amount_currency']), sorted(base['tax_tag_ids'].ids))
            for base, vals in accounting['base_lines_to_update']]
    if move.id:
        rows = [r for _, r in sorted((b['record'].id, r) for b, r in zip(bases, rows, strict=True))]
    return totals, buckets, rows


def representation(line, amount, precision):
    quantity = number(line.quantity) * amount / number(line.price_subtotal)
    qty = float_round(float(quantity), precision_digits=precision)
    price = line.price_unit
    name = line.name or line.account_id.display_name
    if number(qty) != quantity:
        if line.product_id and line.product_id.type != 'service':
            raise ValidationError(_("Adjust shares to preserve product quantity for %s.", name))
        qty = 1
        price = float(amount * 100 / (100 - number(line.discount)))
        name = line.env._("Allocated charge: %s (original %s × %s)", name, line.quantity, line.price_unit)
    return dict(display_type='product', name=str(name), product_id=line.product_id.id,
                product_uom_id=line.product_uom_id.id, account_id=line.account_id.id,
                tax_ids=[Command.set(sorted(line.tax_ids.ids))], analytic_distribution=line.analytic_distribution,
                quantity=qty, price_unit=price, discount=line.discount)


def preview(move, mode, payers):
    move.check_access('read')
    company = move.company_id
    if company not in move.env.companies:
        raise ValidationError(_("Select the source company."))
    charges = move._gt_check_source(company)
    currency = move.currency_id
    step = number(currency.rounding)

    def money(value):
        return units(currency.round(float(value)), step)

    def amounts(values):
        return [float(step * v) for v in values]

    inputs = [dict(partner_id=p.partner_id.id, percentage=p.percentage, requested_amount=p.requested_amount,
                   is_remainder=p.is_remainder, sequence=p.sequence) for p in payers]
    plan = allocate(mode, move.amount_total, charges.mapped('price_subtotal'),
                    [Share(p.percentage, p.requested_amount, p.is_remainder) for p in payers], currency.rounding)
    if mode == 'percentage':
        residual = 100 - sum(number(p.percentage) for p in payers)
        for request in inputs:
            request['effective_percentage'] = float(residual) if request['is_remainder'] else request['percentage']
    configs = [configuration(move, p.partner_id, charges) for p in payers]
    if len({c['commercial'] for c in configs}) != len(payers):
        raise ValidationError(_("Choose distinct commercial billing entities."))
    precision = move.env['decimal.precision'].precision_get
    digits = precision('Product Unit')
    settings = dict(payers=configs, rounding=company.tax_calculation_rounding_method,
                    quantity_digits=digits, display_price_digits=precision('Product Price'),
                    taxes=[tax_definition(t) for t in charges.tax_ids.sorted('id')])
    settings['country'] = company.account_fiscal_country_id.id
    settings['vat_disabled'] = company.vat_disabled
    settings['source_terms'] = [(r.id, r.value, r.value_amount, r.delay_type, r.days_next_month, r.nb_days)
                                for r in move.invoice_payment_term_id.line_ids.sorted('id')]
    source, fingerprint = move._gt_snapshot()
    original = list(map(money, (move.amount_untaxed, move.amount_tax, move.amount_total)))
    calculated, expected, source_rows = native(move, money)
    if original != calculated or any(
            row != (money(line.price_subtotal), sorted(line.tax_tag_ids.ids))
            or money(-line.amount_currency) != row[0] for line, row in zip(charges, source_rows)):
        raise ValidationError(_("Refresh the draft. Native taxes or charge values differ from its journal items."))
    targets = [units(t, step) for t in plan.gross_targets]
    columns = [list(col) for col in zip(*plan.net_rows)]

    def evaluate(i, column):
        lines = []
        for j, (line, amount) in enumerate(zip(charges, column)):
            if amount:
                vals = representation(line, amount, digits)
                discount = number(vals['quantity']) * number(vals['price_unit']) * number(line.discount) / 100
                lines.append(dict(index=j, source=line.id, values=vals, discount_units=money(discount)))
        draft = move.env['account.move'].new(dict(configs[i]['invoice'],
            invoice_line_ids=[Command.create(r['values']) for r in lines]))
        totals, buckets, rows = native(draft, money)
        for entry, (net, tags) in zip(lines, rows, strict=True):
            j = entry['index']
            if net != units(column[j], step) or tags != source_rows[j][1]:
                raise ValidationError(_("Native charge rounding or reporting tags changed. Adjust the allocation."))
            entry['net'] = float(step * net)
            # Restrict analytics to exact shares. Splitting fractional units can
            # move the residual between plans when Odoo prepares analytic items.
            entry['analytic_units'] = {k: str(net * number(v) / 100)
                                       for k, v in (entry['values']['analytic_distribution'] or {}).items()}
        return dict(lines=lines, totals=amounts(totals), buckets=dict(buckets), target=float(step * targets[i]),
                    difference=float(step * (totals[2] - targets[i])))

    results = [evaluate(i, c) for i, c in enumerate(columns)]

    def reconcile():
        totals = [sum(map(money, group)) for group in zip(*(r['totals'] for r in results))]
        buckets, discounts, nets = Counter(), Counter(), Counter()
        analytic = Counter()
        for result in results:
            buckets.update(result['buckets'])
            for row in result['lines']:
                discounts[row['source']] += row['discount_units']
                nets[row['source']] += money(row['net'])
                for key, amount in row['analytic_units'].items():
                    value = number(amount)
                    if value == value.to_integral_value():
                        analytic[row['source'], key] += int(value)
        checks = [dict(source=line.id, net=nets[line.id], discount=discounts[line.id],
                       expected_net=money(line.price_subtotal),
                       expected_discount=money(number(line.quantity)*number(line.price_unit)*number(line.discount)/100),
                       analytic=line.analytic_distribution,
                       analytic_valid=all(analytic[line.id, k] == money(line.price_subtotal) * number(v) / 100
                                          for k, v in (line.analytic_distribution or {}).items())) for line in charges]
        diff = [a-b for a, b in zip(totals, original)]
        valid = (not any(diff) and buckets == expected and all(not r['difference'] for r in results)
                 and all(r['analytic_valid'] and r['net'] == r['expected_net'] and r['discount'] == r['expected_discount'] for r in checks))
        return dict(valid=valid, totals=amounts(totals), differences=amounts(diff), charges=checks,
                    expected_buckets=dict(expected), proposed_buckets=dict(buckets))

    check = reconcile()
    attempts = 0
    if not check['valid']:
        # Single-unit transfers within one charge. Try over-target payers first.
        order = sorted(range(len(results)), key=lambda i: -results[i]['difference'])
        candidates = ((a, b, j) for a in order for b in reversed(order) if a != b
                      for j in range(len(charges)) if columns[a][j] > step)
        for a, b, j in islice(candidates, min(48, 600 // len(charges))):
            attempts += 1
            left, right = columns[a].copy(), columns[b].copy()
            left[j] -= step
            right[j] += step
            old = results[a], results[b]
            results[a], results[b] = evaluate(a, left), evaluate(b, right)
            candidate = reconcile()
            if candidate['valid']:
                check = candidate
                break
            results[a], results[b] = old
    data = dict(version=2, source=source, source_fingerprint=fingerprint, mode=mode, inputs=inputs,
                configuration=settings, configuration_fingerprint=digest(settings), proposals=results,
                reconciliation=check, attempts=attempts, increment=str(step),
                errors=[] if check['valid'] else [
                    move.env._("No exact split found within rounding limits. Adjust gross amounts or percentages and recalculate.")])
    data['fingerprint'] = digest(data)
    return data




