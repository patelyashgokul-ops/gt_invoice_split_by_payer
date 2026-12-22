"""All results are targets in input order. No tax inference or persistence."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction

from odoo.tools.translate import LazyTranslate
from odoo.exceptions import ValidationError


_lt = LazyTranslate(__name__)


@dataclass(frozen=True)
class Share:
    percentage: object = 0
    requested_amount: object = 0
    is_remainder: bool = False


@dataclass(frozen=True)
class Plan:
    gross_targets: tuple
    preliminary_net: tuple
    net_rows: tuple


def number(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValidationError(_lt("Enter a valid number.")) from None
    if not result.is_finite() or abs(result.adjusted()) > 100 or len(result.as_tuple().digits) > 100:
        raise ValidationError(_lt("Enter a finite number within the supported range."))
    return result


def units(value, step):
    quotient = Fraction(number(value)) / Fraction(step)
    if quotient.denominator != 1:
        raise ValidationError(_lt("The value does not match the required increment of %s.", step))
    return int(quotient)


def _apportion(total, weights, residual):
    denominator = sum(weights)
    parts, fractions = zip(*(divmod(total * weight, denominator) for weight in weights))
    result = list(parts)
    order = sorted(range(len(parts)), key=lambda i: (-fractions[i], i != residual, i))
    for i in order[:total - sum(parts)]:
        result[i] += 1
    return result


def allocate(mode, gross, net_lines, shares, rounding):
    step = number(rounding)
    if step <= 0 or mode not in ('percentage', 'fixed'):
        raise ValidationError(_lt("Choose a supported mode and positive currency increment."))
    if not 2 <= len(shares) <= 50:
        raise ValidationError(_lt("Choose between two and fifty payers."))
    total = units(gross, step)
    lines = [units(value, step) for value in net_lines]
    if total <= 0 or not lines or min(lines) <= 0 or sum(lines) > total:
        raise ValidationError(_lt("Check the positive charge lines and gross total."))

    percentage = mode == 'percentage'
    scale = Decimal('0.0001') if percentage else step
    limit = 1000000 if percentage else total
    weights = []
    residual = None
    for i, share in enumerate(shares):
        value, other = (number(share.percentage), number(share.requested_amount))
        if not percentage:
            value, other = other, value
        if other or (share.is_remainder and value):
            raise ValidationError(_lt("Clear unused amounts and automatic payer inputs."))
        if share.is_remainder:
            if residual is not None:
                raise ValidationError(_lt("Only one payer may receive the remainder."))
            residual = i
        elif value <= 0:
            raise ValidationError(_lt("Every explicit share must be positive."))
        weights.append(units(value, scale))
    if residual is not None:
        weights[residual] = limit - sum(weights)
    if sum(weights) != limit or min(weights) <= 0:
        raise ValidationError(_lt("Shares must cover exactly 100 percent or the gross total."))

    targets = _apportion(total, weights, residual)
    columns = _apportion(sum(lines), weights, residual)
    if min(targets + columns) <= 0:
        raise ValidationError(_lt("Too few currency units for positive payer totals."))

    # Apportion against remaining column capacity. Since each row fits in
    # the remaining total, its rounded quotas cannot exceed that capacity.
    remaining = columns.copy()
    rows = []
    with localcontext() as ctx:
        ctx.prec = 512

        def money(values):
            return tuple(v * step for v in values)

        for line in lines:
            row = _apportion(line, remaining, residual)
            remaining = [a - b for a, b in zip(remaining, row)]
            rows.append(money(row))
        return Plan(money(targets), money(columns), tuple(rows))
