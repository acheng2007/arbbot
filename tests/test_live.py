import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

from arb import exchanges, live

NOW = datetime(2026, 12, 31, 20, tzinfo=UTC)


def contract(id, start=NOW, flipped=False):
    raw = {"gameStartTime": start.isoformat()}
    return SimpleNamespace(id=id, raw=raw, flipped=flipped, title="Game", outcome="Home")


def test_only_games_in_progress_are_watched():
    def playing(**since):
        return live.playing(contract("p", NOW - timedelta(**since)), NOW)

    assert playing(hours=2) and playing(minutes=-5)
    assert not playing(hours=6) and not playing(hours=-1)


def test_listed_gap_is_checked_against_the_full_book(monkeypatch):
    """The list says 0.40 but the book has moved to 0.60, so only the listed gap is saved."""

    async def quotes(http, slugs):
        return {
            "p": {
                "bestBidQuote": {"value": "0.39", "currency": "USD"},
                "bestAskQuote": {"value": "0.40", "currency": "USD"},
            }
        }, NOW

    async def book(http, slug):
        level = {"px": {"value": "0.60", "currency": "USD"}, "qty": "100"}
        return {"bids": [], "offers": [level]}, NOW

    async def kalshi(http, tickers):
        # A YES bid at 0.55 means NO can be bought at 0.45.
        return {"k": ({"yes_dollars": [["0.55", "100"]], "no_dollars": [["0.44", "100"]]}, NOW)}

    clock = iter([NOW, NOW])
    monkeypatch.setattr(exchanges, "now", lambda: next(clock, NOW + timedelta(hours=1)))
    monkeypatch.setattr(live, "REFRESH_SECONDS", 0)
    monkeypatch.setattr(live, "polymarket_quotes", quotes)
    monkeypatch.setattr(exchanges, "polymarket_book", book)
    monkeypatch.setattr(exchanges, "kalshi_books", kalshi)
    saved, seen = [], Counter()
    pair = (contract("p"), contract("k"), None)
    until = NOW + timedelta(minutes=1)
    asyncio.run(live.watch(None, None, None, [pair], lambda _: D("0.07"), until, saved.append, seen))
    assert [r["listed_only"] for r in saved] == [True]
    assert saved[0]["buy"] == "Kalshi NO" and saved[0]["profit_at_api_fee"] > 0
    assert seen == {"compared": 1, "listed gap": 1, "gap gone by the time the book was read": 1}
