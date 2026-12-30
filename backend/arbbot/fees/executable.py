"""Pure conservative order bounds. Depth levels are not individual executions."""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal, localcontext


def _binary_bound(policy, fills, now):
    if not policy.effective_at <= now < policy.expires_at or policy.observed_at > now:
        return None
    with localcontext() as context:
        context.prec = 80
        exact = sum(
            (policy.coefficient * f.quantity * f.price * (1 - f.price) for f in fills), Decimal(0)
        )
        if policy.formula == "us_standard":
            # Official cumulative cap applies even when aggregated levels fragment.
            return exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        increment = policy.minimum_execution_quantity
        precision = policy.balance_precision
        if (
            increment is None
            or precision is None
            or any(f.quantity % increment or f.price % Decimal("0.0001") for f in fills)
        ):
            return None
        # Kalshi rebates rounding overpayment across an order's fills, so the total
        # converges to one equivalent fill. When 0.01 contracts at this price is a
        # whole number of balance units, every charge is at least one unit, a rebate
        # is always possible, and less than one unit is left over for the order.
        # Other prices can lose a unit on a fractional fill. Allow one such loss per
        # contract; an order split into more fractional fills could cost more.
        unit = Decimal(precision)
        quantity = sum((f.quantity for f in fills), Decimal(0))
        uneven = sum((f.quantity for f in fills if f.price * increment % unit), Decimal(0))
        losses = 1 + uneven.to_integral_value(rounding=ROUND_CEILING)
        # Each execution also rounds its model fee up by less than a microdollar.
        bound = exact + quantity / increment * Decimal("0.000001") + losses * unit
        return bound.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)


@dataclass(frozen=True)
class FeeFormula:
    validate: Callable
    bound: Callable


def _validate_binary(policy):
    # Built-in policy constraints are checked by ExecutableFeePolicy.
    return None


FORMULAS = {
    "kalshi_quadratic": FeeFormula(_validate_binary, _binary_bound),
    "us_standard": FeeFormula(_validate_binary, _binary_bound),
}


def fee_bound(policy, fills, now):
    provider = FORMULAS.get(policy.formula)
    if (
        not provider
        or not policy.effective_at <= now < policy.expires_at
        or policy.observed_at > now
    ):
        return None
    value = provider.bound(policy, fills, now)
    if value is None or not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        return None
    return value
