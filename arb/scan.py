"""Find live price gaps between Kalshi and Polymarket US and write them to a table.

    python -m arb.scan --out gaps.csv

Every price is a live offer with size behind it, and both fees are taken off. A gap is only a
lead: the two exchanges can settle the same question differently, and both sides may not fill.
"""

import argparse
import asyncio
import csv
import json
import multiprocessing
from collections import Counter, deque
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx

from arb import exchanges, prices
from arb.contracts import from_kalshi, from_polymarket, is_protected
from arb.match import match

MAX_SECONDS_APART = 10
BOOK_CACHE_SECONDS = 30  # Polymarket US serves a stored copy of each book for this long.
MIN_PROFIT = 1  # Dollars. Smaller gaps are not worth reading a book for.
SUSPICIOUS = Decimal("0.10")
PROTECTED = "Kalshi refunds if the player does not play after halftime, Polymarket US does not"
FIELDS = (
    "question outcome buy size kalshi_price polymarket_price kalshi_fee polymarket_fee "
    "before_fees cost profit return_pct yearly_pct profit_at_api_fee settles kalshi_read polymarket_read "
    "check match_score kalshi polymarket kalshi_rule polymarket_rule"
).split()


async def load_catalogs(http_k, http_p, path):
    """List what both exchanges offer. Kalshi's list is kept for a day; prices in it are unused."""

    async def kalshi():
        if path.exists():
            saved = json.loads(path.read_text())
            if exchanges.now() - datetime.fromisoformat(saved["at"]) < timedelta(days=1):
                return saved
        series, changed = await exchanges.kalshi_fees(http_k)
        saved = {
            "at": exchanges.now().isoformat(),
            "events": await exchanges.kalshi_events(http_k),
            "series": series,
            "changed": sorted(changed),
        }
        path.write_text(json.dumps(saved))
        return saved

    return await asyncio.gather(kalshi(), exchanges.polymarket_markets(http_p))


def build(job):
    kind, items = job
    if kind == "kalshi":
        return [from_kalshi(event, market) for event, market in items]
    return [contract for market in items for contract in from_polymarket(market)]


def contracts(events, markets):
    """Describe every contract on both exchanges in the same terms."""
    listed = [
        ({k: v for k, v in e.items() if k != "markets"}, m) for e in events for m in e.get("markets") or []
    ]
    jobs = [("polymarket", markets[i : i + 4000]) for i in range(0, len(markets), 4000)]
    split = len(jobs)
    jobs += [("kalshi", listed[i : i + 4000]) for i in range(0, len(listed), 4000)]
    with ProcessPoolExecutor(mp_context=multiprocessing.get_context("spawn")) as pool:
        done = list(pool.map(build, jobs))
    return [c for part in done[:split] for c in part], [c for part in done[split:] for c in part]


def listed_profit(pair, book, rate_k):
    """The most a pair could make if Polymarket's listed price had unlimited size behind it.

    Only decides which Polymarket books to read, so it uses the lower of the two fees.
    """
    left, _, _ = pair
    listed = {
        side: [{"px": quote, "qty": "1000000"}] if (quote := left.raw.get(key)) else []
        for side, key in (("bids", "bestBidQuote"), ("offers", "bestAskQuote"))
    }
    asks = prices.polymarket_asks(listed)
    if left.flipped:
        asks = asks[::-1]
    _, trade = prices.best_side(prices.kalshi_asks(book), asks, rate_k, prices.POLYMARKET_API)
    return trade and trade["profit"]


def middle(yes_asks, no_asks):
    return (yes_asks[0][0] + 1 - no_asks[0][0]) / 2 if yes_asks and no_asks else None


def quote(pair, kalshi, polymarket, rate_k):
    """One table row from two live books read at about the same time."""
    left, right, score = pair
    (book_k, read_k), (book_p, read_p) = kalshi, polymarket
    asks_k, asks_p = prices.kalshi_asks(book_k), prices.polymarket_asks(book_p)
    if left.flipped:
        asks_p = asks_p[::-1]
    side, trade = prices.best_side(asks_k, asks_p, rate_k, prices.POLYMARKET_APP)
    if not trade:
        return None
    _, api = prices.best_side(asks_k, asks_p, rate_k, prices.POLYMARKET_API)
    theirs = {"yes": "no", "no": "yes"}[side]
    if left.flipped:
        theirs = side
    apart = [middle(*asks_k), middle(*asks_p)]
    check = ""
    if None in apart:
        check = "one exchange has offers on one side only, so its price may mean little"
    elif abs(apart[0] - apart[1]) > SUSPICIOUS:
        check = "prices far apart: rules probably differ or one book is empty"
    elif is_protected(right.raw):
        check = PROTECTED
    ends = [right.raw.get("expected_expiration_time") or right.raw["close_time"]]
    ends.append(left.raw.get("endDate") or ends[0])
    days = max(1, (datetime.fromisoformat(max(ends)) - exchanges.now()).days)
    return {
        **trade,
        "question": right.title,
        "outcome": right.outcome,
        "buy": f"Kalshi {side.upper()} + Polymarket {theirs.upper()}",
        "return_pct": 100 * trade["profit"] / trade["cost"],
        "yearly_pct": 36500 * trade["profit"] / trade["cost"] / days,
        "profit_at_api_fee": api["profit"],
        "settles": max(ends)[:10],
        "kalshi_read": read_k,
        "polymarket_read": read_p,
        "check": check,
        "match_score": round(score, 2),
        "kalshi": right.id,
        "polymarket": left.id,
        "kalshi_rule": right.raw["rules_primary"],
        "polymarket_rule": left.raw["description"],
    }


async def live_rows(http_k, http_books, pairs, rate, outcomes):
    """Read both live books for each pair within a few seconds of each other."""
    first, again, rows = deque(pairs), deque(), []
    while first or again:
        # A pair waiting for a fresh copy goes first once it is due, before the copy ages again.
        if again and (not first or again[0][1] <= exchanges.now()):
            pair, due, tries = again.popleft()
            await asyncio.sleep(max(0, (due - exchanges.now()).total_seconds()))
        else:
            pair, tries = first.popleft(), 0
        left, right, _ = pair
        try:
            book, read_at = await exchanges.polymarket_book(http_books, left.id)
            kalshi = (await exchanges.kalshi_books(http_k, [right.id]))[right.id]
        except (httpx.HTTPError, ValueError, KeyError):
            outcomes["book could not be read"] += 1
            continue
        if book is None:
            outcomes["not open for trading"] += 1
        elif abs((read_at - kalshi[1]).total_seconds()) <= MAX_SECONDS_APART:
            outcomes["read live on both"] += 1
            if row := quote(pair, kalshi, (book, read_at), rate(right)):
                rows.append(row)
        elif tries < 3:  # A stored copy: come back once it has expired.
            again.append((pair, read_at + timedelta(seconds=BOOK_CACHE_SECONDS + 1), tries + 1))
            again = deque(sorted(again, key=lambda waiting: waiting[1]))
        else:
            outcomes["quotes too far apart in time"] += 1
    return rows


async def scan(catalog, limit):
    outcomes = Counter()
    async with httpx.AsyncClient(timeout=30) as client:
        # The pace each exchange allowed when tried. Polymarket blocks a sixth book in 10 seconds.
        http_k = exchanges.PublicHTTP(client, 0.4)
        http_p = exchanges.PublicHTTP(client, 0.1)
        http_books = exchanges.PublicHTTP(client, 10.5, burst=5)
        kalshi, markets = await load_catalogs(http_k, http_p, catalog)
        left, right = contracts(kalshi["events"], markets)
        outcomes["Kalshi contracts"], outcomes["Polymarket US contracts"] = len(right), len(left)
        pairs = match(left, right)
        outcomes["matched pairs"] = len(pairs)
        # Matching takes a while, so read the quotes again before using them.
        fresh = {m["slug"]: m for m in await exchanges.polymarket_markets(http_p)}
        pairs = [(replace_raw(a, fresh[a.id]), b, score) for a, b, score in pairs if a.id in fresh]
        rows = await price_pairs(http_k, http_books, pairs, kalshi, limit, outcomes)
    return rows, outcomes


def key(pair):
    return pair[0].id, pair[1].id


def replace_raw(contract, raw):
    contract.raw = raw
    return contract


def rates(kalshi):
    """A function giving a Kalshi contract's fee rate, or None when it is not known."""
    changed = set(kalshi["changed"])

    def rate(contract):
        event = contract.raw["event"]
        if event["event_ticker"] in changed:
            return None
        return prices.kalshi_rate(kalshi["series"].get(event["series_ticker"], {}))

    return rate


async def price_pairs(http_k, http_books, pairs, kalshi, limit, outcomes):
    rate = rates(kalshi)
    known = [p for p in pairs if rate(p[1]) is not None]
    outcomes["fee unknown"] = len(pairs) - len(known)
    books = await exchanges.kalshi_books(http_k, [p[1].id for p in known])
    gaps = {key(p): listed_profit(p, books[p[1].id][0], rate(p[1])) for p in known if p[1].id in books}
    outcomes["quoted on both"] = sum(g is not None for g in gaps.values())
    likely = [p for p in known if (gaps.get(key(p)) or 0) >= MIN_PROFIT]
    outcomes["listed prices could make a dollar after fees"] = len(likely)
    likely.sort(key=lambda p: gaps[key(p)], reverse=True)
    rows = await live_rows(http_k, http_books, likely[:limit], rate, outcomes)
    rows.sort(key=lambda r: r["profit"], reverse=True)
    outcomes["live gap after fees"] = sum(r["profit"] > 0 for r in rows)
    return rows


def text(value):
    if isinstance(value, Decimal):
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return value.isoformat(timespec="seconds") if isinstance(value, datetime) else value


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("gaps.csv"))
    parser.add_argument("--catalog", type=Path, default=Path("kalshi-catalog.json"))
    parser.add_argument("--limit", type=int, default=300, help="most pairs to read live")
    args = parser.parse_args()
    rows, outcomes = asyncio.run(scan(args.catalog, args.limit))
    with args.out.open("w", newline="") as file:
        writer = csv.DictWriter(file, FIELDS)
        writer.writeheader()
        writer.writerows({k: text(row[k]) for k in FIELDS} for row in rows)
    for name, count in outcomes.items():
        print(f"{count:>7}  {name}")
    for row in rows[:25]:
        mark = "?" if row["check"] else " "
        print(
            f"{mark} ${row['profit']:>7.2f} on ${row['cost']:>8.2f} ({row['yearly_pct']:.1f}% a year) "
            f"{row['settles']}  {row['buy']}  {row['question'][:60]} / {row['outcome'][:30]}"
        )


if __name__ == "__main__":
    main()
