import math

import pytest

from arb.contracts import from_kalshi, from_polymarket
from arb.match import Contract, bounds_from_text, match, same_bounds, veto


def contract(id="a", event="e", title="", outcome="", rule="", bounds=None, code=""):
    return Contract(id, event, title, outcome, rule, bounds, code)


def polymarket(slug, question, title=None, description="", kind="futures", **more):
    sides = more.pop("sides", [{}, {}])
    found = from_polymarket(
        {"slug": slug, "question": question, "title": title, "description": description,
         "marketType": kind, "marketSides": sides, **more}
    )  # fmt: skip
    return found if kind == "moneyline" else found[0]


def kalshi(ticker, title, outcome, rule, sub_title="", **more):
    event = {"event_ticker": ticker.rsplit("-", 1)[0], "series_ticker": ticker.split("-")[0]}
    market = {"ticker": ticker, "yes_sub_title": outcome, "rules_primary": rule, **more}
    return from_kalshi({**event, "title": title, "sub_title": sub_title}, market)


def pair_up(left, right):
    """Match without the text search, which needs far more contracts than a test has."""
    near = [(i, j, 1.0) for i in range(len(left)) for j in range(len(right))]
    return match(left, right, floor=0.5, near=near)


def team(name, code):
    return {"team": {"name": name, "safeName": name.split()[-1], "abbreviation": code}}


def spread(line):
    return polymarket(
        f"asc-x-{line}", "Will the Rovers cover?", kind="spreads", line=line,
        description=f"This market will settle to Yes if Ashford Rovers covers a {line} point spread "
        "in the Ashford Rovers vs Bexley Hawks game scheduled for January 3, 2027.",
        sides=[team("Ashford Rovers", "ash"), team("Bexley Hawks", "bex")],
    )  # fmt: skip


@pytest.mark.parametrize(
    ("text", "bounds"),
    [
        ("Above 0.3%", (0.3, math.inf, False)),
        ("30 or more", (30, math.inf, True)),
        ("20+ receiving yards", (20, math.inf, True)),
        ("46° to 47°", (46, 47, True)),
        ("below $2,500", (-math.inf, 2500, False)),
        ("Jane Doe", None),
    ],
)
def test_reading_a_threshold(text, bounds):
    assert bounds_from_text(text) == bounds


def test_thresholds_that_mean_the_same():
    assert same_bounds((30, math.inf, True), (29.5, math.inf, False))
    assert not same_bounds((30, math.inf, True), (30, math.inf, False))
    assert not same_bounds((30, math.inf, True), None)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Rain in Oslo on Jan 3, 2027", "Rain in Oslo on Jan 4, 2027"),
        ("Champion in 2027", "Champion in 2028"),
        ("BTC price at 1 PM on Jan 3", "BTC price at 2 PM on Jan 3"),
        ("Highest temperature in Oslo", "Lowest temperature in Oslo"),
        ("Top 5 finisher", "Top 10 finisher"),
        ("Party nominee for mayor", "Mayor"),
        ("First half total", "Total"),
        ("Doe 1+ passing touchdowns", "Doe 1+ touchdowns"),
        ("Number 1 song in January", "Number 1 song in 2027"),
    ],
)
def test_similar_questions_that_differ(a, b):
    assert veto(contract(title=a), contract(title=b))


def test_by_the_last_day_is_before_the_next():
    a, b = contract(title="Launch by Dec 31, 2026"), contract(title="Launch before Jan 1, 2027")
    assert veto(a, b) is None


def test_positive_spread_is_the_other_team_not_winning_by_more():
    ours, theirs = spread("-3.5"), spread("3.5")
    assert (ours.outcome, ours.flipped) == ("Ashford Rovers wins by over 3.5", False)
    assert (theirs.outcome, theirs.flipped) == ("Bexley Hawks wins by over 3.5", True)


def test_spread_matches_the_team_that_must_win():
    rule = "If {} wins the Ashford vs Bexley game on Jan 3, 2027 by more than 3.5 points"
    listed = [
        kalshi(f"KXS-27JAN03-{code}3", "Ashford vs Bexley: Spread", f"{name} wins by over 3.5 points",
               rule.format(name), strike_type="greater", floor_strike="3.5")
        for code, name in (("ASH", "Ashford"), ("BEX", "Bexley"))
    ]  # fmt: skip
    found = pair_up([spread("-3.5"), spread("3.5")], listed)
    assert {(a.flipped, b.id) for a, b, _ in found} == {
        (False, "KXS-27JAN03-ASH3"),
        (True, "KXS-27JAN03-BEX3"),
    }


def test_people_and_cities_are_told_apart():
    left = [
        polymarket("x-w-aa", "2027 League Champion", "New York Yetis", "New York Yetis win in 2027"),
        polymarket("x-w-bb", "2027 League Champion", "New York Moles", "New York Moles win in 2027"),
        polymarket("x-w-cc", "2027 League Champion", "Southern", "Southern win in 2027"),
    ]
    right = [
        kalshi(f"KXL-27-{i}", "2027 League Champion", name, f"If {name} wins in 2027")
        for i, name in enumerate(("New York M", "New York Y", "Texas Southern", "Southern"))
    ]
    found = {a.id: b.outcome for a, b, _ in pair_up(left, right)}
    assert found == {"x-w-aa": "New York Y", "x-w-bb": "New York M", "x-w-cc": "Southern"}


def test_a_game_gives_each_team_and_does_not_confuse_similar_names():
    game = polymarket(
        "aec-x", "Who will win?", kind="moneyline",
        description="This market will settle to the winner of the Southern vs Texas Southern game "
        "scheduled for January 2, 2027.",
        sides=[team("Southern", "sou"), team("Texas Southern", "tso")],
    )  # fmt: skip
    listed = [
        kalshi(f"KXG-27JAN02-{i}", "Southern University vs Texas Southern", name,
               f"If {name} wins the Southern University vs Texas Southern game on Jan 2, 2027")
        for i, name in enumerate(("Texas Southern", "Southern University"))
    ]  # fmt: skip
    found = {(a.outcome, a.flipped): b.outcome for a, b, _ in pair_up(game, listed)}
    assert found == {
        ("Southern", False): "Southern University",
        ("Texas Southern", True): "Texas Southern",
    }


def test_first_half_is_not_the_whole_game():
    half = polymarket(
        "asc-h", "Will the Rovers cover?", kind="spreads", line="-1.5",
        description="This market will settle to Yes if Rovers covers a -1.5 goal spread at halftime in "
        "the Rovers vs Hawks match.",
        sides=[team("Rovers", "rov"), team("Hawks", "haw")],
    )  # fmt: skip
    full = kalshi("KXS-1-R", "Rovers vs Hawks: Spread", "Rovers wins by more than 1.5 goals", "If Rovers win")
    assert veto(half, full)


def test_protected_player_market_gives_way_to_the_plain_one():
    theirs = polymarket(
        "td-lee", "Will Sam Lee record 1+ touchdowns?", "Sam Lee 1+", kind="props",
        description="This market will settle to Yes if Sam Lee records 1 or more touchdowns "
        "in the Ashford vs Bexley game scheduled for January 3, 2027.",
    )  # fmt: skip
    rule = "If Sam Lee records 1+ touchdowns in the Ashford vs Bexley game originally scheduled for "
    rule += "Jan 3, 2027, then the market resolves to Yes."
    refund = "This Contract is designated as protected."
    plain = kalshi("TD-G-LEE", "Ashford vs Bexley: Touchdowns", "Sam Lee: 1+", rule)
    protected = kalshi(
        "TDPROT-G-LEE", "Ashford vs Bexley: Touchdowns", "Sam Lee: 1+", rule, rules_secondary=refund
    )
    assert [p[1].id for p in pair_up([theirs], [protected, plain])] == ["TD-G-LEE"]
