# Status

Updated December 31, 2026.

**Current gate:** Gate 1 in [AGENTS.md](../AGENTS.md), are there real gaps?

**Live evidence so far:** one day, December 30, 2026, read between 19:44 and 19:49 UTC.
The scanner matched 12,764 pairs from about 52,900 Polymarket US markets and 152,500 Kalshi contracts, and 10,449 had prices on both sides.
Of those, 176 could have made a dollar or more after fees on listed prices, and the 75 most promising had both live order books read within 10 seconds of each other.
33 still showed a gap after fees at the 0.11 Polymarket US rate, and none was worth trading:

- The biggest, measles cases above 10,000 in 2026, is a settlement difference. Polymarket US counts only what the CDC has posted by December 31, when the last posted count is 9,934. Kalshi's rule has no such wording.
- The rest are thin, wrongly matched, or tie money up until 2028 for well under 1 percent. The largest was $785 on $128,257 until November 2028.
- The best one that should settle in early 2027 was $27.62 on $4,728, on the Best Director Oscar. That is 0.6 percent for about ten weeks.

**Known limits:** Polymarket US allows about five order-book reads every ten seconds, so gaps that last seconds, such as during live games, are missed.
A full run of `python -m arb.scan` that read only the top eight books also worked, about 25 minutes later.

**Direction from Adam, December 31:** look for gaps during live events, where speed matters, and have the bot place both orders itself.
`arb/live.py` watches games in progress. `arb/trade.py` is the order code. It is switched off and has only been tested with pretend exchanges.

**Live games, December 31, 20:00 to 20:31 UTC:** 828 matched pairs in college football, NBA, NHL and college basketball.
Of 19,535 price comparisons, 117 showed a gap after fees on listed prices. The full order books were then read for 104 of them, and 103 no longer showed a gap.
The one that did was SMU vs UCLA, UCLA by more than 17.5: $31.79 on $1,421. The two books were read 2 seconds apart in a game where prices were moving, so it may not have been fillable.
About half of the planned comparisons were skipped because the two exchanges' prices were not from the same moment.

**Blocking:** seeing gaps shorter than 30 seconds needs an API key on both exchanges. Placing orders also needs Adam's spending and loss limits and a clear go-ahead.

**Next action:** run `python -m arb.live` during live US games, and record how often gaps appear, how big they are, and how long they last.
