# Arbbot

Finds live price gaps between Kalshi and Polymarket US, with both exchanges' fees taken off.
It reads public data only.
No command connects to an account or places an order.

## Run it

```sh
python -m venv .venv && . .venv/bin/activate
pip install . --group dev
python -m arb.scan --out gaps.csv
```

The first run takes longer because it lists every open Kalshi event, which it then keeps for a day in `kalshi-catalog.json`.
After that, most of the time goes on Polymarket US order books, which can only be read about five every ten seconds.

To follow only the games being played right now:

```sh
python -m arb.live --minutes 60 --out live.csv
```

Polymarket US refreshes its public prices every 30 seconds, so this misses shorter gaps.
Prices as they change need an API key on both exchanges.

## How it works

1. `arb/exchanges.py` lists every open contract on both exchanges.
2. `arb/contracts.py` describes each one in the same terms: the question, what YES means, the deciding rule, and any number range.
3. `arb/match.py` pairs contracts that ask the same question. It finds the closest wording, rejects pairs whose dates, numbers, or key words disagree, then keeps the best one-to-one pairs. No events, teams, or tickers are listed anywhere in it.
4. `arb/prices.py` works out the cost of buying YES on one exchange and NO on the other, walking both order books and taking off both fees.
5. `arb/scan.py` runs all of this and writes the table.
6. `arb/live.py` does the same for games in progress, over and over, and checks each gap against the full order books.
7. `arb/trade.py` buys both sides of a gap within a spending and loss limit. It is switched off: no command uses it, and it has never been run against a real exchange.

## Reading the table

- `profit` uses the 0.11 Polymarket US fee rate that new traders pay in the app. `profit_at_api_fee` uses the 0.0695 API rate.
- `yearly_pct` spreads the return over the days until both sides settle, since the money is tied up until then. It uses the latest date the exchanges list, so an early result pays more a year than shown.
- `check` marks pairs whose prices are far apart or quoted on one side only. That usually means a wrong match, different rules, or a nearly empty book.
- `kalshi_rule` and `polymarket_rule` must be read side by side before any trade. The matcher compares questions, not every settlement clause.
- A row is a lead and not a guaranteed profit, because both sides may not fill and the two exchanges may settle differently.

Fee sources: [Polymarket US](https://docs.polymarket.us/fees) and [Kalshi](https://kalshi.com/docs/kalshi-fee-schedule.pdf).
