"""Answer-grounding check: every number in the model's answer must match a
number Python produced (a tool observation) or the user typed.

Matching respects the precision the answer uses: "5.6%" matches 5.610143,
"$727K" matches 726929.95, "$2.98 million" matches 2980272.55. Signs are
ignored ("fell 1.67%" vs -1.672754). Small integers (<= 12) are exempt
because they are almost always counts or ordinals from the question
("top 5", "Q2", "4 quarters").

Known gaps (documented in the walkthrough): it cannot tell whether a
correct number is attached to the wrong label, and it cannot verify
numbers the model derives itself (sums, differences) - those are flagged,
which is intended: the model should call a tool instead. Small integers
marked as quantities ("12%", "$5") are not exempt.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, List

# Things that look numeric but are labels, not quantities.
_LABELS = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b"      # ISO dates
    r"|\b\d{4}-Q[1-4]\b"          # 2025-Q2
    r"|\b\d{4}-\d{2}\b"           # 2025-05
    r"|\bQ[1-4]\b"                # Q2
    r"|\bR\d+\b",                 # result ids R3
    re.I)
_NUM = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?"
    r"(?:\s*(million|billion|thousand|[MBK])(?![A-Za-z]))?", re.I)
_SCALE = {"million": 1e6, "m": 1e6, "billion": 1e9, "b": 1e9, "thousand": 1e3, "k": 1e3}
SMALL_INT_EXEMPT = 12


@dataclass(frozen=True)
class Number:
    text: str
    value: float
    tolerance: float
    is_small_int: bool


def extract_numbers(text: str, scaled: bool = True) -> List[Number]:
    out = []
    clean = _LABELS.sub(" ", text or "")
    for m in _NUM.finditer(clean):
        # "12%" or "$5" are quantities, never exempt counts like "top 5".
        quantity_marked = clean[m.end():m.end() + 1] == "%" or clean[max(0, m.start() - 1):m.start()] == "$"
        whole, frac, suffix = m.group(1).replace(",", ""), m.group(2) or "", m.group(3)
        scale = _SCALE[suffix.lower()] if (scaled and suffix) else 1.0
        decimals = len(frac) - 1 if frac else 0
        value = float(whole + frac) * scale
        out.append(Number(text=m.group(0).strip(), value=value,
                          tolerance=0.5 * 10 ** (-decimals) * scale,
                          is_small_int=(not frac and scale == 1 and value <= SMALL_INT_EXEMPT
                                        and not quantity_marked)))
    return out


def unverified_numbers(answer: str, sources: Iterable[str]) -> List[str]:
    """Numbers in ``answer`` that match nothing in ``sources``."""
    source_values = [n.value for s in sources for n in extract_numbers(s, scaled=False)]
    bad = []
    for n in extract_numbers(answer):
        if n.is_small_int:
            continue
        if not any(abs(n.value - s) <= n.tolerance + 1e-9 * max(1.0, abs(s)) for s in source_values):
            bad.append(n.text)
    return bad
