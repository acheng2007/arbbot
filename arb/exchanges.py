"""Read public market data from both exchanges. Nothing here signs in or places orders."""

import asyncio
import json
from collections import deque
from datetime import UTC, datetime, timedelta

import httpx

KALSHI = "https://external-api.kalshi.com/trade-api/v2"
POLYMARKET = "https://gateway.polymarket.us"


def now():
    return datetime.now(UTC)


class PublicHTTP:
    """Paced reads that wait out rate limits and report how old a cached answer is."""

    def __init__(self, client, interval, burst=1):
        """Allow `burst` requests in every `interval` seconds."""
        self.client, self.interval = client, interval
        self.lock, self.recent = asyncio.Lock(), deque([0.0] * burst, maxlen=burst)
        self.blocked_until = 0.0

    async def read(self, url, params=None):
        """Return (payload, time the exchange produced it)."""
        clock = asyncio.get_running_loop().time
        for attempt in range(12):
            async with self.lock:
                ready = max(self.recent[0] + self.interval, self.blocked_until)
                await asyncio.sleep(max(0, ready - clock()))
                self.recent.append(clock())
            try:
                response = await self.client.get(url, params=params)
            except httpx.TransportError:
                await asyncio.sleep(1 + attempt)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                # Hold every request back, not only this one, or the block never clears.
                headers = response.headers
                wait = headers.get("x-ratelimit-reset") or headers.get("retry-after") or 1 + attempt
                self.blocked_until = clock() + min(float(wait), 15) + 0.5
                continue
            response.raise_for_status()
            age = timedelta(seconds=int(response.headers.get("age") or 0))
            return json.loads(response.text, parse_float=str), now() - age
        raise httpx.HTTPError(f"no answer from {url}")

    async def get(self, url, params=None):
        return (await self.read(url, params))[0]


async def polymarket_markets(http):
    """Every open Polymarket US market."""
    found, start = {}, 0
    while True:
        pages = await asyncio.gather(
            *(
                http.get(
                    f"{POLYMARKET}/v1/markets",
                    {"limit": 100, "offset": offset, "active": "true", "closed": "false"},
                )
                for offset in range(start, start + 5000, 100)
            )
        )
        found.update((m["slug"], m) for page in pages for m in page["markets"])
        if len(pages[-1]["markets"]) < 100:
            return list(found.values())
        start += 5000


async def kalshi_events(http):
    """Every open Kalshi event with its markets. Slow, because these reads are rate limited."""
    events, cursor = [], ""
    while True:
        page = await http.get(
            f"{KALSHI}/events",
            {"limit": 200, "status": "open", "with_nested_markets": "true", "cursor": cursor},
        )
        events += page["events"]
        cursor = page.get("cursor")
        if not cursor:
            return events


async def kalshi_fees(http):
    """(fee terms by series, events whose fees differ from their series)."""
    series = (await http.get(f"{KALSHI}/series"))["series"]
    changes = await http.get(f"{KALSHI}/events/fee_changes", {"limit": 1000})
    terms = {s["ticker"]: {k: s.get(k) for k in ("fee_type", "fee_multiplier")} for s in series}
    return terms, {c["event_ticker"] for c in changes["event_fee_changes"]}


async def kalshi_books(http, tickers):
    """{ticker: (book, time read)}, reading 100 books per request."""

    async def batch(chunk):
        data, at = await http.read(f"{KALSHI}/markets/orderbooks", [("tickers", t) for t in chunk])
        return {b["ticker"]: (b["orderbook_fp"], at) for b in data["orderbooks"]}

    tickers = sorted(set(tickers))
    chunks = [tickers[i : i + 100] for i in range(0, len(tickers), 100)]
    books = {}
    for found in await asyncio.gather(*map(batch, chunks)):
        books.update(found)
    return books


async def polymarket_book(http, slug):
    """(book, time read). The book is None when the market is not open for trading."""
    data, at = await http.read(f"{POLYMARKET}/v1/markets/{slug}/book")
    book = data["marketData"]
    if book["marketSlug"] != slug:
        raise ValueError(f"asked for {slug}, got {book['marketSlug']}")
    return (book if book["state"] == "MARKET_STATE_OPEN" else None), at
