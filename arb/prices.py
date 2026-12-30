"""Work out what buying both sides of a matched pair really costs, fees included.

Buying YES on one exchange and NO on the other pays $1 a contract if both settle the same way.
"""

from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, Decimal

CENT = Decimal("0.01")
# https://docs.polymarket.us/fees: what a new trader pays in the app, and through the API.
POLYMARKET_APP = Decimal("0.11")
POLYMARKET_API = Decimal("0.0695")
# https://kalshi.com/docs/kalshi-fee-schedule.pdf: multiplied by the series' own multiplier.
KALSHI = Decimal("0.07")
KALSHI_FEE_TYPES = {
    "quadratic",
    "quadratic_with_maker_fees",
    "quadratic_with_combo_maker_fees",
}


def kalshi_rate(series):
    """Taker rate for a series, or None if its fee formula is one we do not know."""
    if series.get("fee_type") not in KALSHI_FEE_TYPES or series.get("fee_multiplier") is None:
        return None
    return KALSHI * Decimal(str(series["fee_multiplier"]))


def asks_from_bids(bids):
    """A resting bid of 0.40 for one side is an offer of the other side at 0.60."""
    return sorted((1 - price, size) for price, size in bids)


def kalshi_asks(book):
    """(YES asks, NO asks), cheapest first."""
    yes, no = (
        [(Decimal(price), Decimal(size)) for price, size in book.get(side) or []]
        for side in ("yes_dollars", "no_dollars")
    )
    return asks_from_bids(no), asks_from_bids(yes)


def polymarket_asks(book):
    """(YES asks, NO asks), cheapest first, where YES is the exchange's long side."""

    def levels(side):
        found = []
        for level in book.get(side) or []:
            if level["px"].get("currency") != "USD":
                raise ValueError("price is not in USD")
            found.append((Decimal(level["px"]["value"]), Decimal(level["qty"])))
        return found

    return sorted(levels("offers")), asks_from_bids(levels("bids"))


def fee(rate, fills, rounding):
    exact = sum((rate * size * price * (1 - price) for price, size in fills), Decimal(0))
    return exact.quantize(CENT, rounding=rounding)


def take(asks, size):
    fills, left = [], size
    for price, available in asks:
        used = min(available, left)
        if used > 0:
            fills.append((price, used))
            left -= used
    return fills


def price_trade(asks_k, asks_p, size, rate_k, rate_p):
    fills_k, fills_p = take(asks_k, size), take(asks_p, size)
    cost_k, cost_p = (sum(p * s for p, s in fills) for fills in (fills_k, fills_p))
    # Kalshi rounds up to a hundredth of a cent. Rounding up to a cent can only overstate it.
    fee_k = fee(rate_k, fills_k, ROUND_CEILING)
    fee_p = fee(rate_p, fills_p, ROUND_HALF_EVEN)
    cost = cost_k + cost_p + fee_k + fee_p
    return {
        "size": size,
        "kalshi_price": cost_k / size,
        "polymarket_price": cost_p / size,
        "kalshi_fee": fee_k,
        "polymarket_fee": fee_p,
        "before_fees": size - cost_k - cost_p,
        "cost": cost,
        "profit": size - cost,
    }


def best_trade(asks_k, asks_p, rate_k, rate_p):
    """The whole number of contracts that would make the most, or lose the least, after fees."""
    depth = min(sum((s for _, s in asks), Decimal(0)) for asks in (asks_k, asks_p))
    # Profit per contract only changes where one side moves to its next price.
    steps, total = {Decimal(1)}, [Decimal(0), Decimal(0)]
    for i, asks in enumerate((asks_k, asks_p)):
        for _, size in asks:
            total[i] += size
            steps.add(min(total[i], depth))
    sizes = {s.to_integral_value(rounding=ROUND_FLOOR) for s in steps}
    sizes = [s for s in sizes if 1 <= s <= depth]
    trades = [price_trade(asks_k, asks_p, s, rate_k, rate_p) for s in sizes]
    return max(trades, key=lambda t: t["profit"], default=None)


def best_side(kalshi, polymarket, rate_k, rate_p):
    """Compare both ways round. Each argument is (YES asks, NO asks)."""
    options = [
        (name, best_trade(asks_k, asks_p, rate_k, rate_p))
        for name, asks_k, asks_p in (
            ("yes", kalshi[0], polymarket[1]),
            ("no", kalshi[1], polymarket[0]),
        )
    ]
    options = [(name, trade) for name, trade in options if trade]
    return max(options, key=lambda o: o[1]["profit"], default=(None, None))
