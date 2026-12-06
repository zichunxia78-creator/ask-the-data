"""Which calendar periods did the USER actually state?

Used by tools._check_sources: a period labelled period_source='user' must
equal a period found here, not merely co-occur with some time word.
"Q3" with "2024" elsewhere is not "2025-Q3".

Recognised (case-insensitive):
    2025 / calendar 2025              -> the year
    2025-Q2, Q2 2025, Q2              -> quarter
    second quarter (of 2025), 2nd quarter
    2025-05, May 2025, May            -> month (full or 3-letter name)
    first/second half (of 2025), H1   -> half year
    first/last N months of 2025       -> N-month range
    2025-04-01 to 2025-06-30          -> explicit date range (also "between A and B", "A/B")
    last year / this year             -> relative to today's date
Not resolved on purpose (the agent must ask): "last quarter", "recently",
seasons such as "summer", fiscal years.

A quarter/month/half without a year takes the years the user mentioned in
the conversation, or, if none, the years the dataset covers.

Breakdowns: if the user asks for a series ("quarter by quarter", "monthly",
"each quarter", "trend"...), whole quarters/months inside a stated period
also count as stated (e.g. 2025-Q3 inside "quarter by quarter in 2025").
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Iterable, List, Optional, Sequence, Tuple

import pandas as pd

Span = Tuple[pd.Timestamp, pd.Timestamp]          # inclusive start, inclusive end

_MONTHS = ["january", "february", "march", "april", "may", "june", "july",
           "august", "september", "october", "november", "december"]
_MONTH_RX = "|".join(sorted({m for m in _MONTHS} | {m[:3] for m in _MONTHS if m != "may"} | {"sept"},
                            key=len, reverse=True))
_ORD = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "last": 4}
_WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
            "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}

_YEAR = r"(20\d{2})"
_OFYEAR = rf"(?:\s+(?:of\s+|in\s+)?{_YEAR})?"
BREAKDOWN = re.compile(r"quarter[- ]by[- ]quarter|month[- ]by[- ]month|quarterly|monthly|each (quarter|month)|"
                       r"per (quarter|month)|by (quarter|month)|every (quarter|month)|trend|over time|series", re.I)


def _q(y: int, q: int) -> Span:
    s = pd.Timestamp(y, 3 * q - 2, 1)
    return s, s + pd.offsets.QuarterEnd(0)


def _m(y: int, m: int) -> Span:
    s = pd.Timestamp(y, m, 1)
    return s, s + pd.offsets.MonthEnd(0)


def _y(y: int) -> Span:
    return pd.Timestamp(y, 1, 1), pd.Timestamp(y, 12, 31)


def stated_periods(texts: Sequence[str], coverage_years: Iterable[int],
                   today: Optional[dt.date] = None) -> List[Span]:
    """Every calendar span the user's messages state explicitly."""
    today = today or dt.date.today()
    joined = " ".join(texts)
    low = joined.lower()
    # years the user mentioned anywhere; default years for year-less mentions
    mentioned = sorted({int(y) for y in re.findall(rf"(?<!\d){_YEAR}(?!\d)", low)})
    if re.search(r"\blast year\b", low):
        mentioned.append(today.year - 1)
    if re.search(r"\bthis year\b", low):
        mentioned.append(today.year)
    default_years = sorted(set(mentioned)) or sorted(set(coverage_years))
    years = lambda y: [int(y)] if y else default_years
    spans: List[Span] = []
    rest = low                                         # text not yet claimed by a specific pattern

    def take(rx: str):
        """Yield matches of rx in the unclaimed text, then blank them out."""
        nonlocal rest
        found = list(re.finditer(rx, rest))
        for m in found:
            yield m.groups()
        for m in reversed(found):
            rest = rest[:m.start()] + " " * (m.end() - m.start()) + rest[m.end():]

    # vague or non-calendar periods: consume them (and their year) WITHOUT producing a span,
    # so "summer of 2025" or "FY2025" never counts as the user stating calendar 2025
    for _ in take(rf"(?:{_YEAR}\s+)(?:summer|winter|spring|fall|autumn|holiday season)"):
        pass
    for _ in take(rf"\b(?:summer|winter|spring|fall|autumn|holiday season|holidays|christmas)(?:\s+(?:of\s+)?{_YEAR})?"):
        pass
    for _ in take(r"\bf\.?\s?y\.?\s*'?\d{2,4}\b|\bfiscal(?:\s+year)?(?:\s+'?\d{2,4})?"):
        pass
    # explicit date ranges
    for a, b in take(r"(\d{4}-\d{2}-\d{2})\s*(?:/|\.\.|to|through|until|and|-)\s*(\d{4}-\d{2}-\d{2})"):
        spans.append((pd.Timestamp(a), pd.Timestamp(b)))
    for _ in take(r"\d{4}-\d{2}-\d{2}"):         # a lone date is not a stated period (nor its whole year)
        pass
    # quarters: 2025-Q2, 2025 Q2, Q2 2025, Q2
    for y, q in take(rf"{_YEAR}[-\s]?q([1-4])\b"):
        spans.append(_q(int(y), int(q)))
    for q, y in take(rf"\bq([1-4])(?:[-\s,]+(?:of\s+)?{_YEAR})?\b"):
        spans += [_q(yy, int(q)) for yy in years(y)]
    # "second quarter (of 2025)"; "last quarter" alone is relative, so it is not resolved
    for o, y in take(rf"\b(first|1st|second|2nd|third|3rd|fourth|4th|last)\s+quarter{_OFYEAR}"):
        if o == "last" and not y:
            continue
        spans += [_q(yy, _ORD[o]) for yy in years(y)]
    # halves
    for o, y in take(rf"\b(first|second|1st|2nd)\s+half{_OFYEAR}"):
        h = 1 if o in ("first", "1st") else 2
        spans += [(pd.Timestamp(yy, 6 * h - 5, 1), _m(yy, 6 * h)[1]) for yy in years(y)]
    for h, y in take(rf"\bh([12])(?:\s+{_YEAR})?\b"):
        spans += [(pd.Timestamp(yy, 6 * int(h) - 5, 1), _m(yy, 6 * int(h))[1]) for yy in years(y)]
    # first/last N months of 2025
    for fl, n, y in take(rf"\b(first|last)\s+(\d{{1,2}}|{'|'.join(_WORDNUM)})\s+months{_OFYEAR}"):
        n = int(n) if n.isdigit() else _WORDNUM[n]
        if 1 <= n <= 12:
            for yy in years(y):
                spans.append((pd.Timestamp(yy, 1, 1), _m(yy, n)[1]) if fl == "first"
                             else (pd.Timestamp(yy, 13 - n, 1), pd.Timestamp(yy, 12, 31)))
    # months: 2025-05, May 2025, May
    for y, mo in take(rf"(?<!\d){_YEAR}-(\d{{2}})(?![-\d])"):
        if 1 <= int(mo) <= 12:
            spans.append(_m(int(y), int(mo)))
    may_is_month = bool(re.search(r"\bmay\s+(?:of\s+)?20\d{2}|\bin may\b", low))
    for name, y in take(rf"\b({_MONTH_RX})\b\.?(?:\s+(?:of\s+)?{_YEAR})?"):
        if name == "may" and not y and not may_is_month:
            continue                                   # "may" the verb
        idx = next(i for i, m in enumerate(_MONTHS) if m.startswith(name[:3]))
        spans += [_m(yy, idx + 1) for yy in years(y)]
    # whole years: only years still standing on their own, plus relative years
    whole = {int(y) for y in re.findall(rf"(?<!\d){_YEAR}(?!\d)", rest)}
    if re.search(r"\blast year\b", rest):
        whole.add(today.year - 1)
    if re.search(r"\bthis year\b", rest):
        whole.add(today.year)
    spans += [_y(y) for y in sorted(whole)]
    return list(dict.fromkeys(spans))


def is_stated(span: Span, stated: Sequence[Span], breakdown: bool) -> bool:
    """Exact match, or (when the user asked for a series) a whole quarter or
    month lying inside a stated span."""
    if span in stated:
        return True
    if not breakdown:
        return False
    start, end = span
    whole_month = start.day == 1 and end == start + pd.offsets.MonthEnd(0)
    whole_quarter = start.day == 1 and start.month in (1, 4, 7, 10) and end == start + pd.offsets.QuarterEnd(0)
    return (whole_month or whole_quarter) and any(a <= start and end <= b for a, b in stated)
