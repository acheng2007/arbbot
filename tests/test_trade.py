import asyncio
import base64
from decimal import Decimal as D

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from arb.trade import Fill, Kalshi, Limits, Plan, Polymarket, Refused, Trader, break_even, worst_cost

PLAN = Plan("KX-A", "no", "slug-a", True, 10, D("0.40"), D("0.50"), D("0.07"), D("0.0695"))


class Fake:
    """An exchange that answers with prepared fills and records what it was asked."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    async def _answer(self, *asked):
        self.asked.append(asked)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def buy(self, *asked):
        return await self._answer("buy", *asked)

    async def sell(self, *asked):
        return await self._answer("sell", *asked)


def take(polymarket, kalshi, limits=None, plan=PLAN):
    limits = limits or Limits(D(100), D(20))
    trader = Trader(kalshi, polymarket, limits)
    return asyncio.run(trader.take(plan)), limits


def test_both_sides_fill():
    kalshi = Fake(Fill(D(10), D("0.50")))
    result, limits = take(Fake(Fill(D(10), D("0.40"))), kalshi)
    assert (result.open, limits.lost_today, limits.stopped) == (0, 0, False)
    assert kalshi.asked[0][:4] == ("buy", "KX-A", "no", D(10))


def test_only_what_filled_first_is_hedged():
    kalshi = Fake(Fill(D(3), D("0.50")))
    result, _ = take(Fake(Fill(D(3), D("0.40"))), kalshi)
    assert kalshi.asked[0][3] == 3 and result.open == 0


def test_nothing_is_hedged_when_the_first_side_misses():
    kalshi = Fake()
    result, limits = take(Fake(Fill()), kalshi)
    assert not kalshi.asked and result.open == 0 and not limits.stopped


def test_missed_hedge_is_sold_back_and_counted_as_a_loss():
    polymarket = Fake(Fill(D(10), D("0.40")), Fill(D(6), D("0.35")))
    result, limits = take(polymarket, Fake(Fill(D(4), D("0.50"))))
    assert polymarket.asked[1] == ("sell", "slug-a", True, D(6))
    assert result.open == 0 and not limits.stopped
    # 6 x 0.05 lost on the price, plus fees on buying and selling six contracts.
    assert limits.lost_today == D("0.30") + 6 * D("0.0695") * (D("0.24") + D("0.2275"))


def test_open_position_stops_the_bot():
    result, limits = take(Fake(Fill(D(10), D("0.40")), Fill(D(2), D("0.30"))), Fake(Fill()))
    assert result.open == 8 and limits.stopped
    assert limits.lost_today > 8 * D("0.40")
    with pytest.raises(Refused):
        limits.check(PLAN)


def test_an_error_while_hedging_stops_the_bot_without_selling():
    polymarket, limits = Fake(Fill(D(10), D("0.40"))), Limits(D(100), D(20))
    with pytest.raises(TimeoutError):
        take(polymarket, Fake(TimeoutError()), limits)
    assert limits.stopped and len(polymarket.asked) == 1


@pytest.mark.parametrize(
    "limits", [Limits(D(9), D(20)), Limits(D(100), D(5), D(5)), Limits(D(100), D(5), stopped=True)]
)
def test_limits_refuse_before_any_order(limits):
    polymarket = Fake()
    with pytest.raises(Refused):
        take(polymarket, Fake(), limits)
    assert not polymarket.asked


def test_a_trade_that_loses_after_fees_is_refused():
    plan = Plan("KX-A", "no", "s", True, 10, D("0.49"), D("0.50"), D("0.07"), D("0.0695"))
    with pytest.raises(Refused, match="fees"):
        Limits(D(100), D(20)).check(plan)


def test_break_even_covers_both_fees():
    price = break_even(PLAN, D("0.40"))
    assert price == D("0.56")
    cost = D("0.40") + D("0.0695") * D("0.24") + price + D("0.07") * price * (1 - price)
    assert cost <= 1
    assert worst_cost(PLAN) == D("9.35")


def test_orders_are_written_as_yes_prices():
    no = Kalshi.order("KX-A", "no", D(3), D("0.30"))
    assert (no["side"], no["price"], no["count"]) == ("ask", "0.7000", "3.00")
    short = Polymarket.order("s", "BUY", False, D(3), D("0.30"))
    assert short["intent"] == "ORDER_INTENT_BUY_SHORT" and short["price"]["value"] == "0.7000"
    # Selling NO down to a cent means accepting a YES price up to 0.99.
    assert Polymarket.order("s", "SELL", False, D(3), D("0.01"))["price"]["value"] == "0.9900"


def test_polymarket_signature():
    key = ed25519.Ed25519PrivateKey.generate()
    account = Polymarket(None, "id", base64.b64encode(key.private_bytes_raw()).decode())
    headers = account.headers("POST", "/v1/orders")
    message = f"{headers['X-PM-Timestamp']}POST/v1/orders".encode()
    key.public_key().verify(base64.b64decode(headers["X-PM-Signature"]), message)
