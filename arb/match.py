"""Find contracts on two exchanges that ask the same question, without naming any event.

This follows the usual approach for this problem:
1. Retrieve: TF-IDF over the contract text gives each contract its closest few on the other side.
2. Veto: drop a pair if its numbers, dates, places in time, or distinctive words disagree.
3. Agree: keep a pair only if each side is the other's best, helped by sibling outcomes of the
   same event also matching each other.

A match means the questions look the same. Settlement rules still need reading before a trade.
"""

import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import cache, lru_cache

import numpy as np
from scipy.sparse import csr_matrix
from sklearn.feature_extraction.text import TfidfVectorizer

NEIGHBOURS = 20
MIN_AGREEMENT = 0.6  # How well the two outcomes must name the same person, team, or thing.
RIVAL_MARGIN = 0.1  # An outcome of the same event may not name it better than this.
MIN_COVERAGE = 0.6  # Share of a question's distinctive words the other side must also use.
MONTHS = "january february march april may june july august september october november december"
MONTH = {name[:3]: i for i, name in enumerate(MONTHS.split(), 1)}
MONTH_NAMES = "|".join((*MONTHS.split(), *MONTH, "sept"))
SHORT_MONTHS = set(MONTH) - {"may", "mar"}
# Different names for the same thing in general use. No events, teams, or tickers belong here.
SYNONYMS = (
    (r"\bd/st\b", "dst"),
    (r"\bpro(fessional)? football\b", "nfl"),
    (r"\bpro(fessional)? basketball\b", "nba"),
    (r"\bpro(fessional)? baseball\b", "mlb"),
    (r"\bpro(fessional)? hockey\b", "nhl"),
    (r"\bnfl championship( game)?\b|\bsuper bowl\b|\bbig game\b", "nfl champion"),
    (r"\b(championship|champions|champion|title)\b", "champion"),
    (r"\b(winner|wins|won|winning)\b", "win"),
    (r"(?<!\w)(us|u\.s\.?|united states)( of america)?(?!\w)", "usa"),
    (r"\b(new york city)\b", "nyc"),
    (r"\b(maximum|max|high)\b", "highest"),
    (r"\b(minimum|min|low)\b", "lowest"),
    (r"\b1st\b", "first"), (r"\b2nd\b", "second"), (r"\b3rd\b", "third"), (r"\b4th\b", "fourth"),
    (r"\bst\b", "state"),
    (r"\bbasis points?\b|\bbp\b", "bps"),
    (r"\bmaintains?( rate)?\b|\bno change\b|\bunchanged\b", "hold"),
    (r"\b(decrease|cuts?|lowers?)\b", "cut"), (r"\b(increase|hikes?|raises?)\b", "hike"),
    (r"\bcovers? (?:a )?-(?=\d)", "win by over "),
    (r"\b(combine|combined|collectively)( score)?( for)?\b", "combined"),
    (r"\b(goalscorer|goal scorer|golden boot|most goals)\b", "goalscorer"),
    (r"\bat halftime\b", "first half"), (r"\bpresidential\b", "president"),
    (r"\bmayoral\b", "mayor"), (r"\bgubernatorial\b", "governor"),
    (r"\byear[- ]over[- ]year\b", "yoy"), (r"\bmonth[- ]over[- ]month\b", "mom"),
    (r"\bepl\b", "english premier league"), (r"\blaliga\b", "la liga"),
    (r"\bworld series\b", "mlb champion"), (r"\bcollege mlb champion\b", "college baseball champion"),
    (r"\bcollege baseball champion( champion)+\b", "college baseball champion"),
    (r"\batp\b", "mens pro tennis"), (r"\bwta\b", "womens pro tennis"),
    (r"(?<!\w)(number one|number 1|no\. ?1|#1)( ranked)?\b", "ranked no1"),
    (r"\bdraws?\b|\btied?\b|\bties\b", "tie"),
    (r"\bmens\b", "men"), (r"\bwomens\b", "women"), (r"\(w\)", " women "),
    (r"\bfed\b", "federal reserve"),
)  # fmt: skip
SYNONYMS = tuple((re.compile(a), b) for a, b in SYNONYMS)
BOILERPLATE = set(
    "a an the of in on at by to for and or if is be will this that then market resolve resolves "
    "settle settles yes no outcome sourced from as its it with any who what which when how "
    "originally scheduled listing event instrument game match professional during "
    "upcoming scheduled date place based time et est edt utc pm am date winner win season "
    "regular does their".split()
)
# If only one side has one of these, the questions differ however similar the rest is.
PIVOTS = set(
    "nominee nominees nominated nomination primary caucus runoff special first second third fourth "
    "half quarter inning period overtime set map highest lowest men women not last worst least "
    "most fewest lieutenant vice relegation relegated qualify qualifier qualifiers seed points "
    "assists rebounds yards touchdowns receptions interceptions sacks core headline "
    "democratic republican above below cut hike hold margin spread total turnout "
    "announce mention say rookie coach defensive offensive comeback mvp "
    "eastern western atlantic pacific north south east west matchup both exact doubles "
    "president senate house governor mayor jr dst "
    "passing rushing receiving goods finalist correct steals blocks strikeouts corners cards "
    "penalty kickoff opening closing yoy".split()
)


@lru_cache(maxsize=200_000)
def normalise(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    text = re.sub(r"['`]", "", text)
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    for pattern, replacement in SYNONYMS:
        text = pattern.sub(replacement, text)
    return text


def stem(word):
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


STOP = {stem(w) for w in BOILERPLATE}
PIVOTS = {stem(w) for w in PIVOTS}
# These change the question wherever they appear, so both sides must have them or neither.
STRICT = {"combined", "women"}
STATS = {"passing", "rushing", "receiving", "scrimmage"}
# Words in an outcome that describe a range or a unit and do not name who or what it is about.
UNITS = {stem(w) for w in "over under more less than least or higher lower greater fewer between point "
         "goals runs rounds maps games full ou o u bps percent degrees f c k m b total cover covers record "
         "wins spread margin by".split()}  # fmt: skip


def words(text):
    return [stem(w) for w in re.findall(r"[a-z]+|\d+(?:\.\d+)?", normalise(text))]


@lru_cache(maxsize=200_000)
def deadlines(text):
    """Last days that count: "before Jan 1, 2027" and "by Dec 31, 2026" are the same one."""
    text, found = normalise(text), set()
    for word, m, d, y in re.findall(rf"\b(before|by) ({MONTH_NAMES})\.? (\d{{1,2}}),? (20[2-9]\d)", text):
        try:
            day = date(int(y), MONTH[m[:3]], int(d))
        except ValueError:
            continue
        found.add(day - timedelta(days=1) if word == "before" else day)
    found |= {date(int(y) - 1, 12, 31) for y in re.findall(r"\bbefore (20[2-9]\d)\b", text)}
    return found


@lru_cache(maxsize=200_000)
def dates(text):
    """Calendar days (month, day) and years named in the text."""
    text = normalise(text)
    names = MONTH_NAMES
    days = set()
    for m, first, last in re.findall(rf"\b({names})\.? (\d{{1,2}})(?:-(\d{{1,2}}))?\b(?!\.\d)", text):
        days |= {(MONTH[m[:3]], int(d)) for d in (first, last) if d}
    years = {int(y) for y in re.findall(r"\b(20[2-9]\d)\b", text)}
    for last in deadlines(text):
        days.add((last.month, last.day))
        years.add(last.year)
    years |= {int(a[:2] + b) for a, b in re.findall(r"\b(20[2-9]\d)-(\d\d)\b", text)}
    return days, years


def months(text):
    """Months named in the text, leaving out "may" and "march", which are also plain words."""
    found = re.findall(r"\b([a-z]{3,9})\b", normalise(text))
    names = {w for w in MONTHS.split() if w not in ("may", "march")}
    return {MONTH[w[:3]] for w in found if w in names or w == "sept" or w in SHORT_MONTHS}


def clocks(text):
    """Times of day as minutes, except the 11:59 PM that only marks the end of a day."""
    found = re.findall(r"\b(\d{1,2})(?::(\d\d))? ?([ap])m\b", normalise(text))
    times = {int(h) % 12 * 60 + int(m or 0) + 720 * (half == "p") for h, m, half in found}
    return times - {1439}


def numbers(text):
    return set(re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\d.]*[a-z])", normalise(text)))


@dataclass
class Contract:
    """One YES/NO contract, described only by its own exchange's words."""

    id: str
    event: str  # Contracts that are outcomes of one question share this.
    title: str  # The question.
    outcome: str  # What YES means.
    rule: str  # The sentence that decides it.
    bounds: tuple | None = None  # (low, high) that YES covers, or None.
    code: str = ""  # The exchange's short code for the outcome, such as "por".
    flipped: bool = False  # YES here is the exchange's NO side.
    optional: frozenset = frozenset()  # Words the other exchange may leave out, like a nickname.
    raw: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        self.text = f"{self.title}. {self.outcome}. {self.rule}"
        self.terms = [w for w in words(self.text) if w not in STOP]
        self.bag = set(self.terms)
        self.asked = {w for w in words(self.title) if w not in STOP}
        self.asked -= {stem(w) for w in self.optional}
        self.head = self.asked | {w for w in words(self.outcome) if w not in STOP}
        self.names = [w for w in words(self.outcome) if w not in STOP | PIVOTS | UNITS and not w[0].isdigit()]
        self.outcome_days = dates(self.outcome)[0]
        self.days, self.years = dates(self.text)
        self.deadlines = deadlines(self.text)
        self.title_days = dates(self.title)[0]
        self.months, self.all_months = months(self.title), months(self.text)
        self.months |= {m for m, _ in self.title_days}
        self.all_months |= {m for m, _ in self.days}
        self.clocks = clocks(self.text)
        # Numbers in the question other than dates and the threshold, such as "top 5" or "week 17".
        known = {str(n) for day in self.days for n in day} | {str(y) for y in self.years}
        known |= {str(y % 100) for y in self.years}
        known |= {f"{n:g}" for n in (self.bounds or ())[:2] if math.isfinite(n)}
        times = re.sub(r"\b\d{1,2}(:\d\d)? ?[ap]m\b|\d+(st|nd|rd|th)\b", " ", normalise(self.title))
        self.counts = {f"{float(n):g}" for n in numbers(times)} - known
        self.numbers = {f"{float(n):g}" for n in numbers(self.text)}


NUMBER = r"(-?\d+(?:\.\d+)?)\s*(?:%|k\b|bps|degrees|f\b|c\b)?"


def bounds_from_text(text):
    """Range that YES covers, read from phrases such as 'over 2.5', '30 or more', '40 to 41'."""
    text = normalise(text).replace("$", "")
    if m := re.search(rf"\b(?:between )?{NUMBER} (?:to|and|-) {NUMBER}(?=\W|$)", text):
        low, high = float(m[1]), float(m[2])
        if low < high:
            return low, high, True
    if m := re.search(rf"(?:over|above|more than|greater than|exceeds?|>) ?{NUMBER}", text):
        return float(m[1]), math.inf, False
    if m := re.search(rf"(?:at least) {NUMBER}|{NUMBER}\s*(?:or (?:more|above|higher|greater)|\+)", text):
        return float(m[1] or m[2]), math.inf, True
    if m := re.search(rf"(?:under|below|less than|fewer than|<) ?{NUMBER}", text):
        return -math.inf, float(m[1]), False
    if m := re.search(rf"(?:at most) {NUMBER}|{NUMBER}\s*or (?:less|below|lower|fewer)", text):
        return -math.inf, float(m[1] or m[2]), True
    return None


def edges(bounds):
    """Equivalent spellings of a bound: 30 or more is over 29.5, or over 29.99."""
    low, high, closed = bounds
    lows = {low - 0.5, low - 0.01, low - 1} if closed else {low}
    highs = {high + 0.5, high + 0.01, high + 1} if closed else {high}
    return lows, highs


def same_bounds(a, b):
    if a is None or b is None:
        return a is b
    (low_a, high_a), (low_b, high_b) = edges(a), edges(b)
    if a[2] == b[2]:
        return math.isclose(a[0], b[0]) and math.isclose(a[1], b[1])

    def meet(x, y):
        return any(math.isclose(i, j) or i == j for i in x for j in y)

    return meet(low_a, low_b) and meet(high_a, high_b)


def veto(a, b):
    """Return why two contracts cannot be the same, or None."""
    if not same_bounds(a.bounds, b.bounds):
        return "threshold"
    if a.days and b.days and not a.days & b.days:
        return "day"
    if a.deadlines and b.deadlines and not a.deadlines & b.deadlines:
        return "deadline"
    if a.outcome_days and b.outcome_days and not a.outcome_days & b.outcome_days:
        return "outcome day"
    if (a.title_days and not b.days) or (b.title_days and not a.days):
        return "day on one side"
    if a.clocks and b.clocks and not a.clocks & b.clocks:
        return "time"
    if odd := (a.counts - b.numbers) | (b.counts - a.numbers):
        return "number: " + " ".join(sorted(odd))
    if (a.bag ^ b.bag) & STRICT or (a.head ^ b.head) & STATS:
        return "word: kind of total"
    if (a.months and not a.months & b.all_months) or (b.months and not b.months & a.all_months):
        return "month"
    if a.years and b.years and not a.years & b.years:
        return "year"
    if odd := ((a.head & PIVOTS) - b.bag) | ((b.head & PIVOTS) - a.bag):
        return "word: " + " ".join(sorted(odd))
    return None


def agreement(a, b, weight):
    """How far two outcomes name the same person, team, or thing, from 0 to 1.

    None means that neither outcome names anything, as with "over 39.5 points".
    """
    if not a.names or not b.names:
        return None if not a.names and not b.names else 0.0
    if len(a.code) > 1 and a.code == b.code:
        return 1.0
    left, right, shared = Counter(a.names), Counter(b.names), 0.0
    totals = [sum(weight.get(w, 1) * n for w, n in side.items()) for side in (left, right)]
    both = left & right
    shared = sum(weight.get(w, 1) * n for w, n in both.items())
    left, right = left - both, right - both
    initials = [w for w in (*left, *right) if len(w) == 1]
    for x in left:  # "Inter" for "Internazionale", "Los Angeles L" for "Los Angeles Lakers".
        for y in right:
            short, long = sorted((x, y), key=len)
            if long.startswith(short) and (len(short) >= 4 or len(short) == 1):
                shared += min(weight.get(x, 1), weight.get(y, 1))
                right = right - Counter([y])
                initials = [w for w in initials if w not in (x, y)]
                break
    if initials:  # "New York M" is not the Yankees.
        return 0.0
    # The small second part prefers "Southern" for "Southern" over "Texas Southern".
    return 0.9 * min(1.0, shared / min(totals)) + 0.1 * min(1.0, shared / max(totals))


def neighbours(left, right, k=NEIGHBOURS, chunk=400):
    """Yield (left index, right index, cosine) for the k closest contracts to each on the left."""
    vectoriser = TfidfVectorizer(analyzer=lambda c: c.terms, sublinear_tf=True, max_df=0.2)
    vectoriser.fit([*left, *right])
    a, b = (vectoriser.transform(x).astype(np.float32) for x in (left, right))
    b = csr_matrix(b.T)
    for start in range(0, a.shape[0], chunk):
        scores = (a[start : start + chunk] @ b).tocsr()
        for row in range(scores.shape[0]):
            lo, hi = scores.indptr[row], scores.indptr[row + 1]
            data, cols = scores.data[lo:hi], scores.indices[lo:hi]
            best = np.argpartition(-data, k)[:k] if len(data) > k else np.arange(len(data))
            for j in best:
                yield start + row, int(cols[j]), float(data[j])


def coverage(a, b, weight):
    """Share of the distinctive words in a's question that b mentions anywhere."""
    total = sum(weight[w] for w in a.asked)
    return sum(weight[w] for w in a.asked & b.bag) / total if total else 0.0


def match(left, right, floor=0.72, near=None):
    """Return [(left contract, right contract, score)], at most one per contract."""
    counts = Counter(w for c in (*left, *right) for w in c.bag)
    size = len(left) + len(right)
    weight = {w: math.log(1 + size / n) for w, n in counts.items()}
    siblings = [defaultdict(list), defaultdict(list)]
    for group, side in zip(siblings, (left, right), strict=True):
        for c in side:
            group[c.event].append(c)

    @cache
    def rivals(i, event):
        """The best agreement any outcome of an event has with this contract."""
        a = left[i]
        return max(
            (agreement(a, b, weight) or 0 for b in siblings[1][event] if same_bounds(a.bounds, b.bounds)),
            default=0,
        )

    @cache
    def rivals_back(j, event):
        b = right[j]
        return max(
            (agreement(a, b, weight) or 0 for a in siblings[0][event] if same_bounds(a.bounds, b.bounds)),
            default=0,
        )

    found = []
    for i, j, cosine in near or neighbours(left, right):
        a, b = left[i], right[j]
        if veto(a, b):
            continue
        cover = min(coverage(a, b, weight), coverage(b, a, weight))
        if cover < MIN_COVERAGE:
            continue
        agree = agreement(a, b, weight)
        if agree is not None and (
            agree < MIN_AGREEMENT
            or agree < rivals(i, b.event) - RIVAL_MARGIN
            or agree < rivals_back(j, a.event) - RIVAL_MARGIN
        ):
            continue
        found.append((i, j, 0.35 * cosine + 0.45 * cover + 0.2 * (1 if agree is None else agree)))
    # Sibling outcomes that also pair up are strong evidence that the events are the same.
    best = {}
    for i, j, score in found:
        if score > best.get((i, right[j].event), 0):
            best[i, right[j].event] = score
    support, sizes = defaultdict(float), Counter(c.event for c in left)
    for (i, event), score in best.items():
        support[left[i].event, event] += score
    ranked = []
    for i, j, score in found:
        share = support[left[i].event, right[j].event] / sizes[left[i].event]
        ranked.append((score + 0.15 * share, score, i, j))
    ranked.sort(reverse=True)
    used_left, used_right, pairs = set(), set(), []
    for _, score, i, j in ranked:
        if i in used_left or j in used_right:
            continue
        used_left.add(i)
        used_right.add(j)
        if score >= floor:
            pairs.append((left[i], right[j], score))
    return pairs
