# Goal

Help Adam find and make real arbitrage trades between Kalshi and Polymarket US, using Adam's own money.

Success is a real trade that made money after fees, or solid evidence from live prices that such trades are not available.
Nothing else counts as success: not architecture, test counts, documentation, or a working demo on synthetic data.

# Why this file changed

By October 15, 2026 the repo had about 13,600 lines of backend code, 9,100 lines of backend tests, 7,000 lines of web code, and 71 files under `docs/`.
It had not qualified one real contract pair.
All 30 real benchmark pairs were stuck at "incomplete", and every passing example was synthetic.

The previous version of this file caused that, in four ways:

1. It asked for a complete platform from the beginning, so every layer was built before anyone checked that tradeable gaps exist.
2. It never required a result on live data, so synthetic fixtures could mark work as done.
3. It kept every pair with an unresolved settlement question out of the opportunities list instead of putting the question to Adam, so no real pair got through.
4. It rewarded more of everything: more abstraction, more edge cases, more handoff files.

Do not bring these patterns back.

# Work in this order

Work only on the first gate that has not been passed.
A gate is passed by its evidence, recorded in the status file, and not by the code written for it.

**Gate 1: Are there real gaps?**
Pull live order books for real same-event pairs on both venues.
Produce one ranked table with the pair, the price on each side, the size available, fees, the gap after fees, and the time both quotes were read.
Repeat it over several days.
Evidence: dated tables from live data, including the pairs with no gap.
If no gap survives fees, stop and tell Adam before building anything else.

**Gate 2: Is a gap safe to trade?**
For the best pairs, show both venues' settlement rules side by side and list each case where they could pay out differently.
Adam decides whether to accept the risk.
Evidence: Adam's yes or no on at least one real pair.

**Gate 3: Does a trade work?**
Adam places a small trade by hand.
Evidence: the actual fills, fees, and settlement compared with what the table predicted.

**Gate 4: Make it repeatable.**
Only now improve speed, alerts, coverage, the web app, or deployment, and only where Gate 3 showed that it limits real trades.

# Before starting any task

Answer these in one or two sentences each, in the pull request or the reply:

- Which gate does this move, and what will Adam be able to see or decide afterwards?
- What is the smallest version that produces that?

If it does not move the current gate, do not do it.
Tell Adam what was skipped and why, even if an older document or issue asks for it.

# Definition of done

A task is done when its result has been shown on live data from both venues.
Show Adam the actual output, such as real pairs and real numbers.

Synthetic, simulated, and recorded data are for tests only.
Never count them as progress on a gate, and always label them.
If live data cannot be reached, say so and report the task as not done.
A finding of "no gap" or "this does not work" is a useful result, so report it plainly.

# Keep it small

- Use the code that exists before writing more. A script that prints a table is enough for Gate 1.
- Do not add a service, framework, database table, abstraction, venue, or contract family unless the current gate cannot be passed without it.
- Prefer deleting to adding. Code that the current gate's path does not use is a candidate for removal.
- Propose large deletions in their own pull request, listing what goes and why, and let Adam merge it.
- Keep pull requests small enough to read in one sitting.
- Do not fix unrelated problems. Mention them in one line.

**Frozen until Gate 3 is passed:** new web screens and visual polish, sign-in and review workflows, tracing and metrics, deployment, new venues, Polymarket International, Jev tuning, and expansion of the automatic settlement grammar.
Fix something frozen only if it blocks the current gate.

# Rules that protect the money

These are not up for simplification:

- Use executable bid and ask prices with available size, never last-trade prices or midpoints.
- Subtract each venue's fees and rounding before calling anything a gap. If a fee is unknown, say so and never treat it as zero.
- Use `Decimal` or integers for money, never floats, and send money through APIs as strings.
- Show when each quote was read, and do not compare quotes that are stale or far apart in time.
- Similar titles do not mean the same contract. Check the event, date, threshold, resolution source, and cancellation rules.
- Show uncertain pairs with their open questions instead of hiding them. Never label them as safe.
- Never call an estimate a guaranteed profit. Both sides may not fill.
- Do not place orders, move funds, or connect to a trading account unless Adam explicitly asks for that step.
- Keep keys and credentials out of git, logs, and the browser.
- Check current exchange documentation before relying on API behavior, fees, or settlement rules.

# Testing

Test the money math and pair matching well, because mistakes there lose money.
Elsewhere, test what would break the current gate.
Run the tests that cover the change, and let CI run the full suite.
For a bug, reproduce it before fixing it.
Never claim that a check passed if it was not run.

# Stack

Keep the current stack: Python, FastAPI, and PostgreSQL in `backend/`, and Next.js in `apps/web/`.
Setup and commands are in `docs/development.md`.
Regenerate the TypeScript client after changing an API schema, and never edit generated files by hand.

# Documents

`docs/status.md` is the only status file.
It says which gate is current, the latest live evidence, what is blocking, and the single next action.
Update it when one of those changes, replace old text instead of appending, and keep it under one page.

Do not create handoff files, roadmaps, or decision records.
This file overrides every other document in the repo.
The roadmap, `docs/decisions/`, `docs/contributing/`, `CONTRIBUTING.md`, and the open issues describe the old plan and are background only.

# Writing and Git

Never use em dashes; use standard hyphens instead.
When writing substantially long Markdown files, put each complete sentence on its own line.
When creating commits, use only the user's configured Git identity as author and committer.
Never add an agent name or an AI or tool identity as an author, committer, co-author, or commit trailer.
