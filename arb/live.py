"""Watch games that are being played now and record every gap between the two exchanges.

    python -m arb.live --minutes 60 --out live.csv

Public reads only. Polymarket US refreshes its public prices every 30 seconds, so this shows how
often gaps appear and whether they last 30 seconds. Seeing shorter ones needs its keyed stream.
"""

import argparse
import asyncio
import csv
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from arb import exchanges, prices, scan
from arb.contracts import is_protected
from arb.match import match

REFRESH_SECONDS = 31
STARTS_SOON = timedelta(minutes=10)
LONGEST_GAME = timedelta(hours=5)
MAX_SECONDS_APART = 3
KEPT = timedelta(seconds=60)
FIELDS = (
    "at kalshi polymarket question outcome buy size kalshi_price polymarket_price cost "
    "profit_at_api_fee profit_at_app_fee listed_only seconds_apart check"
).split()


def playing(contract, now):
    start = contract.raw.get("gameStartTime")
    if not start:
        return False
    since = now - datetime.fromisoformat(start)
    return -STARTS_SOON < since < LONGEST_GAME


async def polymarket_quotes(http, slugs):
    data, at = await http.read(
        f"{exchanges.POLYMARKET}/v1/markets", [*(("slug", s) for s in slugs), ("limit", len(slugs))]
    )
    return {m["slug"]: m for m in data["markets"]}, at


def row(pair, kalshi, book, at, apart, rate, listed_only):
    left, right, _ = pair
    asks_k, asks_p = prices.kalshi_asks(kalshi), prices.polymarket_asks(book)
    if left.flipped:
        asks_p = asks_p[::-1]
    side, trade = prices.best_side(asks_k, asks_p, rate, prices.POLYMARKET_API)
    if not trade:
        return None
    _, app = prices.best_side(asks_k, asks_p, rate, prices.POLYMARKET_APP)
    middles = [scan.middle(*asks_k), scan.middle(*asks_p)]
    far = None not in middles and abs(middles[0] - middles[1]) > scan.SUSPICIOUS
    return {
        "at": at,
        "kalshi": right.id,
        "polymarket": left.id,
        "question": right.title,
        "outcome": right.outcome,
        "buy": f"Kalshi {side.upper()}",
        "size": trade["size"],
        "kalshi_price": trade["kalshi_price"],
        "polymarket_price": trade["polymarket_price"],
        "cost": trade["cost"],
        "profit_at_api_fee": trade["profit"],
        "profit_at_app_fee": app["profit"],
        "listed_only": listed_only,
        "seconds_apart": round(apart, 1),
        "check": "prices far apart" if far else scan.PROTECTED if is_protected(right.raw) else "",
    }


class KalshiHistory:
    """Recent Kalshi books, so an older Polymarket answer is compared with the same moment."""

    def __init__(self):
        self.books = defaultdict(deque)

    async def read(self, http, tickers):
        self.add(await exchanges.kalshi_books(http, tickers))

    def add(self, found):
        for ticker, (book, at) in found.items():
            books = self.books[ticker]
            books.append((at, book))
            while at - books[0][0] > KEPT:
                books.popleft()

    def at(self, ticker, moment):
        """(book, seconds away from the moment), or None when nothing was read close enough."""
        near = [(abs((at - moment).total_seconds()), book) for at, book in self.books[ticker]]
        apart, book = min(near, key=lambda n: n[0], default=(None, None))
        return (book, apart) if apart is not None and apart <= MAX_SECONDS_APART else None


async def watch(http_k, http_p, http_books, pairs, rate, until, save, seen):
    """Compare every pair each time Polymarket publishes, then read the full book of any gap."""
    clock = asyncio.get_running_loop().time
    history, checking = KalshiHistory(), set()

    async def group(chunk):
        while exchanges.now() < until:
            started, now = clock(), exchanges.now()
            live = [p for p in chunk if playing(p[0], now)]
            if live:
                await compare(live)
            await asyncio.sleep(max(1, REFRESH_SECONDS - (clock() - started)))

    async def compare(live):
        try:
            (quotes, at), _ = await asyncio.gather(
                polymarket_quotes(http_p, sorted({p[0].id for p in live})),
                history.read(http_k, [p[1].id for p in live]),
            )
        except httpx.HTTPError:
            seen["failed reads"] += 1
            return
        for pair in live:
            left, right, _ = pair
            market, kalshi = quotes.get(left.id), history.at(right.id, at)
            if not market or market.get("closed"):
                seen["not trading"] += 1
                continue
            if not kalshi:
                seen["no Kalshi price from the same moment"] += 1
                continue
            listed = {
                side: [{"px": market[key], "qty": "1000000"}] if market.get(key) else []
                for side, key in (("bids", "bestBidQuote"), ("offers", "bestAskQuote"))
            }
            found = row(pair, kalshi[0], listed, at, kalshi[1], rate(right), True)
            seen["compared"] += found is not None
            if found and found["profit_at_api_fee"] > 0:
                seen["listed gap"] += 1
                save(found)
                task = asyncio.create_task(confirm(pair))
                checking.add(task)
                task.add_done_callback(checking.discard)

    async def confirm(pair):
        left, right, _ = pair
        for _attempt in range(2):
            try:
                (book, at), _ = await asyncio.gather(
                    exchanges.polymarket_book(http_books, left.id),
                    history.read(http_k, [right.id]),
                )
            except (httpx.HTTPError, ValueError, KeyError):
                seen["gap not checked: failed read"] += 1
                return
            if book is None:
                seen["gap not checked: market paused or closed"] += 1
                return
            kalshi = history.at(right.id, at)
            if kalshi:
                break
            # An old copy, from before Kalshi was read. Ask again once it has expired.
            age = (exchanges.now() - at).total_seconds()
            await asyncio.sleep(max(0, REFRESH_SECONDS - age))
        else:
            seen["gap not checked: old copy of the book"] += 1
            return
        found = row(pair, kalshi[0], book, at, kalshi[1], rate(right), False)
        if found and found["profit_at_api_fee"] > 0:
            seen["gap with size on both books"] += 1
            save(found)
        else:
            seen["no gap in the full books"] += 1

    chunks = [pairs[i : i + 50] for i in range(0, len(pairs), 50)]
    await asyncio.gather(*map(group, chunks))
    await asyncio.gather(*checking)


async def run(catalog, minutes, out):
    async with httpx.AsyncClient(timeout=20) as client:
        http_k = exchanges.PublicHTTP(client, 0.4)
        http_p = exchanges.PublicHTTP(client, 0.1)
        http_books = exchanges.PublicHTTP(client, 10.5, burst=5)
        kalshi, markets = await scan.load_catalogs(http_k, http_p, catalog)
        until = exchanges.now() + timedelta(minutes=minutes)
        markets = [m for m in markets if soon(m, until)]
        left, right = await asyncio.to_thread(scan.contracts, kalshi["events"], markets)
        rate = scan.rates(kalshi)
        pairs = [p for p in await asyncio.to_thread(match, left, right) if rate(p[1]) is not None]
        print(f"{len(pairs)} matched pairs in games on now or soon", flush=True)
        await record(http_k, http_p, http_books, pairs, rate, until, out)


def soon(market, until):
    start = market.get("gameStartTime")
    return bool(start) and exchanges.now() - LONGEST_GAME < datetime.fromisoformat(start) < until


async def record(http_k, http_p, http_books, pairs, rate, until, out):
    seen, new = Counter(), not out.exists()
    with out.open("a", newline="") as file:
        writer = csv.DictWriter(file, FIELDS)
        if new:
            writer.writeheader()

        def save(found):
            writer.writerow({k: scan.text(found[k]) for k in FIELDS})
            file.flush()

        async def report():
            while True:
                await asyncio.sleep(60)
                print(f"{exchanges.now():%H:%M:%S}  {dict(seen)}", flush=True)

        reporting = asyncio.create_task(report())
        await watch(http_k, http_p, http_books, pairs, rate, until, save, seen)
        reporting.cancel()
    for name, count in seen.items():
        print(f"{count:>7}  {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--minutes", type=float, default=60)
    parser.add_argument("--out", type=Path, default=Path("live.csv"))
    parser.add_argument("--catalog", type=Path, default=Path("kalshi-catalog.json"))
    args = parser.parse_args()
    asyncio.run(run(args.catalog, args.minutes, args.out))


if __name__ == "__main__":
    main()
