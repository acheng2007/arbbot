"""Buy both sides of a gap, one after the other, within limits Adam sets.

Polymarket US goes first because its books are thinner. Only what fills there is bought on Kalshi,
at any price that still breaks even. Whatever Kalshi does not fill is sold back on Polymarket, so
the worst case is the loss on that sale, or an open position if nobody will buy it back.

Nothing is sent unless a Trader is given real accounts. No command here creates one yet.
"""

import base64
import time
import uuid
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding

CENT = Decimal("0.01")


class Refused(Exception):
    """The trade breaks a limit, so no order was sent."""


@dataclass(frozen=True)
class Plan:
    ticker: str
    kalshi_side: str  # "yes" or "no"
    slug: str
    long: bool  # Buy Polymarket's long (YES) side, or its short (NO) side.
    size: int
    polymarket_price: Decimal  # Worst price to pay for a contract of the side bought.
    kalshi_price: Decimal  # Worst price seen in the book.
    kalshi_rate: Decimal
    polymarket_rate: Decimal


@dataclass
class Limits:
    per_trade: Decimal  # Most to spend on both sides together, fees included.
    daily_loss: Decimal  # Stop for the day once this much has been lost.
    lost_today: Decimal = Decimal(0)
    stopped: bool = False

    def check(self, plan):
        if self.stopped:
            raise Refused("stopped after an unhedged trade")
        if self.lost_today >= self.daily_loss:
            raise Refused("daily loss limit reached")
        if plan.size < 1:
            raise Refused("nothing to buy")
        if worst_cost(plan) > self.per_trade:
            raise Refused("costs more than the limit per trade")
        if break_even(plan, plan.polymarket_price) < plan.kalshi_price:
            raise Refused("loses money after fees")


def charge(rate, price):
    return rate * price * (1 - price)


def worst_cost(plan):
    each = sum(
        p + charge(r, p)
        for p, r in (
            (plan.polymarket_price, plan.polymarket_rate),
            (plan.kalshi_price, plan.kalshi_rate),
        )
    )
    return (each * plan.size).quantize(CENT, ROUND_CEILING)


def break_even(plan, paid):
    """The highest whole-cent Kalshi price that does not lose money, given what Polymarket cost."""
    left = 1 - paid - charge(plan.polymarket_rate, paid)
    price = left.quantize(CENT, ROUND_FLOOR)
    while price > 0 and price + charge(plan.kalshi_rate, price) > left:
        price -= CENT
    return price


@dataclass(frozen=True)
class Fill:
    size: Decimal = Decimal(0)
    price: Decimal = Decimal(0)  # Average paid or received for a contract of the side traded.


@dataclass
class Result:
    bought: Fill
    hedged: Fill = field(default_factory=Fill)
    sold_back: Fill = field(default_factory=Fill)

    @property
    def open(self):
        """Contracts held on Polymarket with nothing against them."""
        return self.bought.size - self.hedged.size - self.sold_back.size


class Trader:
    def __init__(self, kalshi, polymarket, limits):
        self.kalshi, self.polymarket, self.limits = kalshi, polymarket, limits

    async def take(self, plan):
        self.limits.check(plan)
        # Until this ends cleanly the bot stays stopped, whatever goes wrong in between.
        self.limits.stopped = True
        bought = await self.polymarket.buy(plan.slug, plan.long, plan.size, plan.polymarket_price)
        result = Result(bought)
        if bought.size:
            highest = break_even(plan, bought.price)
            if highest > 0:
                try:
                    result.hedged = await self.kalshi.buy(plan.ticker, plan.kalshi_side, bought.size, highest)
                except Exception:
                    # It may or may not have filled, so selling back could leave the other side open.
                    self.limits.lost_today += bought.size * bought.price
                    raise
            if result.open > 0:
                result.sold_back = await self.polymarket.sell(plan.slug, plan.long, result.open)
                back = result.sold_back
                fees = plan.polymarket_rate * back.size
                fees *= bought.price * (1 - bought.price) + back.price * (1 - back.price)
                loss = back.size * (bought.price - back.price) + fees + result.open * bought.price
                self.limits.lost_today += max(loss, Decimal(0))
        self.limits.stopped = result.open != 0
        return result


class Kalshi:
    """Signed order entry. https://docs.kalshi.com/api-reference/orders/create-order-v2"""

    base = "https://external-api.kalshi.com"
    path = "/trade-api/v2/portfolio/events/orders"

    def __init__(self, client, key_id, private_key_pem):
        self.client, self.key_id = client, key_id
        self.key = serialization.load_pem_private_key(private_key_pem, password=None)

    def headers(self, method, path):
        now = str(int(time.time() * 1000))
        message = f"{now}{method}{path}".encode()
        if isinstance(self.key, ed25519.Ed25519PrivateKey):
            signature = self.key.sign(message)
        else:
            digest = padding.PSS.DIGEST_LENGTH
            pss = padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=digest)
            signature = self.key.sign(message, pss, hashes.SHA256())
        return {
            "KALSHI-ACCESS-KEY": self.key_id,
            "KALSHI-ACCESS-TIMESTAMP": now,
            "KALSHI-ACCESS-SIGNATURE": base64.b64encode(signature).decode(),
        }

    @staticmethod
    def order(ticker, side, size, price):
        # Orders are written for YES: buying NO at 0.30 is selling YES at 0.70.
        yes = side == "yes"
        return {
            "ticker": ticker,
            "side": "bid" if yes else "ask",
            "count": f"{size:.2f}",
            "price": f"{price if yes else 1 - price:.4f}",
            "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross",
            "client_order_id": str(uuid.uuid4()),
        }

    async def buy(self, ticker, side, size, price):
        order = self.order(ticker, side, size, price)
        response = await self.client.post(
            self.base + self.path, json=order, headers=self.headers("POST", self.path)
        )
        response.raise_for_status()
        answer = response.json()
        filled = Decimal(answer["fill_count"])
        if not filled:
            return Fill()
        paid = Decimal(answer["average_fill_price"])
        return Fill(filled, paid if side == "yes" else 1 - paid)


class Polymarket:
    """Signed order entry. https://docs.polymarket.us/api-reference/orders/create-order"""

    base = "https://api.polymarket.us"
    path = "/v1/orders"

    def __init__(self, client, key_id, secret):
        self.client, self.key_id = client, key_id
        self.key = ed25519.Ed25519PrivateKey.from_private_bytes(base64.b64decode(secret)[:32])

    def headers(self, method, path):
        now = str(int(time.time() * 1000))
        signature = self.key.sign(f"{now}{method}{path}".encode())
        return {
            "X-PM-Access-Key": self.key_id,
            "X-PM-Timestamp": now,
            "X-PM-Signature": base64.b64encode(signature).decode(),
            "Idempotency-Key": str(uuid.uuid4()),
        }

    @staticmethod
    def order(slug, action, long, size, price):
        # The price is always the YES price, also when trading NO.
        yes_price = price if long else 1 - price
        return {
            "marketSlug": slug,
            "type": "ORDER_TYPE_LIMIT",
            "intent": f"ORDER_INTENT_{action}_{'LONG' if long else 'SHORT'}",
            "price": {"value": f"{yes_price:.4f}", "currency": "USD"},
            "quantity": int(size) if size == int(size) else float(size),
            "tif": "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL",
            "manualOrderIndicator": "MANUAL_ORDER_INDICATOR_AUTOMATIC",
            "synchronousExecution": True,
            "maxBlockTime": "2",
        }

    async def send(self, slug, action, long, size, price):
        order = self.order(slug, action, long, size, price)
        response = await self.client.post(
            self.base + self.path, json=order, headers=self.headers("POST", self.path)
        )
        response.raise_for_status()
        fills = [
            (Decimal(e["lastShares"]), Decimal(e["lastPx"]["value"]))
            for e in response.json().get("executions") or []
            if e["type"] in ("EXECUTION_TYPE_FILL", "EXECUTION_TYPE_PARTIAL_FILL")
        ]
        filled = sum((size for size, _ in fills), Decimal(0))
        if not filled:
            return Fill()
        yes_price = sum(size * price for size, price in fills) / filled
        return Fill(filled, yes_price if long else 1 - yes_price)

    async def buy(self, slug, long, size, price):
        return await self.send(slug, "BUY", long, size, price)

    async def sell(self, slug, long, size):
        """Sell at whatever is bid, down to a cent."""
        return await self.send(slug, "SELL", long, size, CENT)
