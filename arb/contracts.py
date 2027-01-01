"""Turn each exchange's own market records into comparable contracts."""

import math
import re

from arb.match import Contract, bounds_from_text, normalise

SENTENCE = re.compile(r"\n|(?<=[a-z\d)])\. (?=[A-Z])")
PART = re.compile(r"\b(?:first|second|third|fourth) (?:half|quarter|period|set|inning)\b", re.I)
SUBJECT = re.compile(r"^Will (?:the )?(.+?) (?:win|cover|score|record|lead|qualify|be)\b")


def from_polymarket(m):
    """A market's contracts: one, or for a two-team game one for each team winning."""
    return [describe(m, 0), describe(m, 1)] if m.get("marketType") == "moneyline" else [describe(m, 0)]


def describe(m, winner):
    sides = m.get("marketSides") or [{}]
    kind = m.get("marketType")
    teams = [s.get("team") or {} for s in sides]
    names = [full_name(t) for t in teams]
    question, title = m.get("question") or "", m.get("title") or ""
    rule = SENTENCE.split(m.get("description") or "")[0]
    rule = re.sub(r" ?\(as of the listing[^)]*\)", "", rule)
    slug, flipped, bounds = m["slug"], False, None
    event = slug.rsplit("-", 1)[0]
    code = teams[0].get("abbreviation") or slug.rsplit("-", 1)[-1]
    outcome, optional = title, set()
    if len(teams) == 2 and all(names):
        for team, name in zip(teams, names, strict=True):
            nickname = min(team.get("name") or "", team.get("safeName") or "", key=len).lower()
            if name.lower() != nickname and name.lower().endswith(nickname):
                optional |= set(nickname.split())
            for nick in {team.get("name"), team.get("safeName")} - {None, ""}:
                short = f"{(team.get('abbreviation') or '').upper()} {nick}"
                rule, question = rule.replace(short, name), question.replace(short, name)
    if kind == "moneyline" and len(names) == 2 and all(names):
        # NO on the first team is the second team winning. Rules on ties need reading.
        outcome, flipped = names[winner], winner == 1
        code = teams[winner].get("abbreviation") or ""
        question = f"{names[0]} vs {names[1]}"
        rule = rule.replace("This market will settle to the winner of", f"{outcome} wins")
        event = slug
    elif kind == "spreads" and len(names) == 2 and all(names) and m.get("line"):
        line = float(m["line"])
        # Covering +3.5 is the same as the other team not winning by over 3.5.
        flipped = line > 0
        outcome = f"{names[flipped]} wins by over {abs(line):g}"
        code = teams[flipped].get("abbreviation") or ""
        question = f"{names[0]} vs {names[1]} spread"
        bounds = (abs(line), math.inf, False)
        rule = re.sub(r"covers? (?:a )?[+-]?[\d.]+", "margin", rule)
    elif kind == "totals" and m.get("line"):
        line = float(m["line"])
        outcome, bounds = f"Over {line:g}", (line, math.inf, False)
    elif not title or "winner" in title.lower():
        subject = SUBJECT.match(question)
        outcome = subject[1] if subject else title
    if kind in ("spreads", "totals") and (part := PART.search(normalise(rule))):
        question = f"{question} {part[0]}"
    if kind not in ("moneyline", "spreads", "totals") and names and names[0]:
        outcome = f"{outcome} {names[0]}" if normalise(names[0]) not in normalise(outcome) else outcome
    if kind in ("futures", "props") and normalise(question) == normalise(title):
        question = rule
    if bounds is None and kind != "moneyline":
        bounds = bounds_from_text(f"{title} . {question}") or bounds_from_text(rule)
    return Contract(
        slug, event, question, outcome, rule, bounds, code.lower(), flipped, frozenset(optional), m
    )


def full_name(team):
    """The longest of a team's names, since some records only have a nickname in 'name'."""
    options = [team.get("name") or "", team.get("safeName") or ""]
    return max(options, key=len)


def is_protected(m):
    """Kalshi refunds these at a fair price if the player does not play after halftime."""
    return "designated as protected" in (m.get("rules_secondary") or "")


def from_kalshi(event, m):
    low, high = (None if m.get(k) is None else float(m[k]) for k in ("floor_strike", "cap_strike"))
    kind = m.get("strike_type")
    if kind in ("greater", "structured") and low is not None:
        bounds = (low, math.inf, False)
    elif kind == "greater_or_equal" and low is not None:
        bounds = (low, math.inf, True)
    elif kind == "less" and high is not None:
        bounds = (-math.inf, high, False)
    elif kind == "less_or_equal" and high is not None:
        bounds = (-math.inf, high, True)
    elif kind == "between" and low is not None and high is not None:
        bounds = (low, high, True)
    else:
        bounds = bounds_from_text(m["yes_sub_title"])
    # Sub-titles such as "EDM vs PIT (Jan 3)" repeat the teams as codes.
    sub_title = re.sub(r"[A-Z&]{2,6} (?:vs|at) [A-Z&]{2,6}", "", event.get("sub_title") or "")
    # A player market and its "protected" twin differ only when the player leaves the game early.
    protected = " Protected" if is_protected(m) else ""
    code = re.sub(r"[\d.]+$", "", m["ticker"].rsplit("-", 1)[-1]).lower()
    return Contract(
        m["ticker"],
        event["event_ticker"],
        f"{event['title']} {sub_title}".strip() + protected,
        m["yes_sub_title"],
        m["rules_primary"],
        bounds,
        code,
        False,
        frozenset(),
        {**m, "event": {k: event.get(k) for k in ("event_ticker", "series_ticker", "title")}},
    )
