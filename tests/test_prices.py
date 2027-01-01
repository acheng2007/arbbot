from decimal import Decimal as D

import pytest

from arb.prices import best_side, best_trade, kalshi_asks, kalshi_rate, polymarket_asks, price_trade

K, P = D("0.07"), D("0.11")


def usd(price, size):
    return {"px": {"value": price, "currency": "USD"}, "qty": size}


def test_a_bid_for_one_side_is_an_offer_of_the_other():
    yes, no = kalshi_asks({"yes_dollars": [["0.40", "5"], ["0.42", "3"]], "no_dollars": [["0.55", "9"]]})
    assert yes == [(D("0.45"), D(9))]
    assert no == [(D("0.58"), D(3)), (D("0.60"), D(5))]
    yes, no = polymarket_asks({"bids": [usd("0.23", "10")], "offers": [usd("0.45", "2"), usd("0.24", "1")]})
    assert yes == [(D("0.24"), D(1)), (D("0.45"), D(2))]
    assert no == [(D("0.77"), D(10))]


def test_prices_must_be_in_dollars():
    with pytest.raises(ValueError, match="USD"):
        polymarket_asks({"offers": [{"px": {"value": "0.4", "currency": "EUR"}, "qty": "1"}]})


def test_trade_takes_off_both_fees():
    trade = price_trade([(D("0.40"), D(100))], [(D("0.50"), D(100))], D(100), K, P)
    # 0.07 x 100 x 0.4 x 0.6 = 1.68 and 0.11 x 100 x 0.5 x 0.5 = 2.75.
    assert (trade["kalshi_fee"], trade["polymarket_fee"]) == (D("1.68"), D("2.75"))
    assert trade["before_fees"] == 10
    assert trade["profit"] == D("5.57")


def test_fee_can_turn_a_gap_into_a_loss():
    trade = best_trade([(D("0.49"), D(100))], [(D("0.49"), D(100))], K, P)
    assert trade["before_fees"] > 0 > trade["profit"]


def test_size_stops_where_the_next_price_loses_money():
    asks_k = [(D("0.30"), D(10)), (D("0.60"), D(1000))]
    trade = best_trade(asks_k, [(D("0.50"), D(500))], K, P)
    assert trade["size"] == 10


def test_size_is_limited_by_the_smaller_side():
    trade = best_trade([(D("0.10"), D(1000))], [(D("0.10"), D("7.9"))], K, P)
    assert trade["size"] == 7


def test_nothing_to_buy():
    assert best_trade([], [(D("0.1"), D(5))], K, P) is None
    assert best_trade([(D("0.1"), D("0.5"))], [(D("0.1"), D(5))], K, P) is None


def test_best_side_buys_opposite_sides():
    cheap, dear = [(D("0.20"), D(10))], [(D("0.90"), D(10))]
    side, trade = best_side((cheap, dear), (dear, cheap), K, P)
    assert side == "yes" and trade["before_fees"] == 6


def test_unknown_fee_is_not_zero():
    assert kalshi_rate({}) is None
    assert kalshi_rate({"fee_type": "flat", "fee_multiplier": 1}) is None
    assert kalshi_rate({"fee_type": "quadratic", "fee_multiplier": 0.5}) == D("0.035")
