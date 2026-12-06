"""Per-turn answer verification for Try the agent (rule-based, no LLM, no API).

Runs AFTER a turn has finished and never changes the turn. Tool execution
("Executed") and answer verification are different things: a tool can run
correctly and the answer can still misstate its result, pick the wrong period,
or leave out the scope.

Covered in this version: answers that cite an aggregate_metric result grouped
by store (store rankings / store totals). Anything else is shown as
"not_checked" instead of being guessed.

Checks
  1. Parameters   metric / period / grouping of the cited result vs what the
                  user actually typed in this conversation (own text parser,
                  not the agent's provenance code)
  2. Recompute    independent pandas recomputation from the prepared CSV
                  (does not import agent.analytics or agent.tools): ranking,
                  amounts, total, shares
  3. Faithful     the answer's $ amounts, percentages, store mentions and rank
                  words compared with the cited result (R1 ...)
  4. Scope        does the agent's own text state the 20-store scope and that
                  the figures are procurement (state sales to retailers)?

Statuses: pass | fail | cannot_determine | not_applicable | not_checked.
No score is computed.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
PREPARED_CSV = ROOT / "data" / "iowa_2025_20_stores_prepared.csv"
VERIFIER = "ui/verify.py (rule-based, no LLM)"

PASS, FAIL, CANNOT, NA, NOT_CHECKED = "pass", "fail", "cannot_determine", "not_applicable", "not_checked"
METRIC_COL = {"dollars": "sales_dollars", "bottles": "sales_bottles", "liters": "sales_liters"}
GROUP_COL = {"store": ("store_no", "store_name")}
FILTERABLE = ("store_no", "county_name", "store_city", "category_name", "vendor_number", "item_no")


def verifier_sha() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]


def check(cid: str, group: str, name: str, status: str, method: str, reason: str, evidence=None) -> dict:
    return {"id": cid, "group": group, "name": name, "status": status, "method": method,
            "reason": reason, "evidence": evidence}


# --------------------------------------------------------------------------
# Independent data access
# --------------------------------------------------------------------------
@lru_cache(maxsize=2)
def load_prepared(path: str = str(PREPARED_CSV)) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[""])
    for c in METRIC_COL.values():
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["ordered_on"] = pd.to_datetime(df["ordered_on"], format="%Y-%m-%d", errors="coerce")
    return df


def parse_period_arg(spec: str) -> Optional[Tuple[pd.Timestamp, pd.Timestamp]]:
    """The tool's period formats: 2025 | 2025-Q2 | Q2 2025 | 2025-05 | 2025-01-01/2025-03-31."""
    s = str(spec or "").strip()
    if m := re.fullmatch(r"(\d{4})", s):
        y = int(m[1]); return pd.Timestamp(y, 1, 1), pd.Timestamp(y, 12, 31)
    if (m := re.fullmatch(r"(\d{4})-?Q([1-4])", s, re.I)) or (m2 := re.fullmatch(r"Q([1-4])[-\s]?(\d{4})", s, re.I)):
        y, q = (int(m[1]), int(m[2])) if m else (int(m2[2]), int(m2[1]))
        a = pd.Timestamp(y, 3 * q - 2, 1); return a, a + pd.offsets.QuarterEnd(0)
    if m := re.fullmatch(r"(\d{4})-(\d{2})", s):
        a = pd.Timestamp(int(m[1]), int(m[2]), 1); return a, a + pd.offsets.MonthEnd(0)
    if m := re.fullmatch(r"(\d{4}-\d{2}-\d{2})\s*(?:/|\.\.|to)\s*(\d{4}-\d{2}-\d{2})", s, re.I):
        return pd.Timestamp(m[1]), pd.Timestamp(m[2])
    return None


def recompute(df: pd.DataFrame, metric: str, period: str, filters: Optional[dict]) -> dict:
    a, b = parse_period_arg(period)
    sub = df[df["ordered_on"].between(a, b)]
    for col, vals in (filters or {}).items():
        vals = [vals] if isinstance(vals, str) else list(vals)
        sub = sub[sub[col].isin([str(v) for v in vals])]
    col = METRIC_COL[metric]
    valid = sub[sub[col].notna()]
    total = float(valid[col].sum())
    g = valid.groupby("store_no")[col].agg(["sum", "size"]).reset_index()
    g = g.sort_values(["sum", "store_no"], ascending=[False, True], kind="stable").reset_index(drop=True)
    g["share_pct"] = g["sum"] / total * 100 if total else float("nan")
    return {"rows_used": len(valid), "total": total, "table": g}


# --------------------------------------------------------------------------
# What the user said (own parser; deliberately independent of agent.provenance)
# --------------------------------------------------------------------------
METRIC_WORDS = {
    "dollars": r"\$|dollar|spend|spent|procurement (?:amount|value)|sales value|revenue",
    "bottles": r"bottle",
    "liters": r"\blit(?:er|re)s?\b|\bvolume\b",
}
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
ORD = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4}


def stated_metrics(text: str) -> List[str]:
    return [m for m, rx in METRIC_WORDS.items() if re.search(rx, text, re.I)]


def stated_periods(text: str, default_year: Optional[int] = None) -> Tuple[List[Tuple[pd.Timestamp, pd.Timestamp, str]], List[str]]:
    """Calendar periods the text states explicitly. Returns (periods, vague phrases).
    A quarter/month/half without a year takes the year of this message, else
    default_year (the single year stated earlier in the conversation)."""
    t = text.lower()
    out, vague = [], re.findall(r"\b(?:this|last|next|past) (?:year|quarter|month)|\bfy ?\d{2,4}\b|fiscal|summer|winter|spring|fall|autumn|ytd", t)
    years = [int(y) for y in re.findall(r"\b(20\d\d)\b", t)]
    used = set()

    def _y():
        return years[0] if len(set(years)) == 1 else (default_year or 0)

    def add(a, b, label, span):
        out.append((a, b, label)); used.update(range(*span))

    for m in re.finditer(r"\b(20\d\d)[-\s]?q([1-4])\b|\bq([1-4])[-\s,]*(?:of\s+)?(20\d\d)?\b", t):
        y = int(m[1] or m[4] or _y())
        q = int(m[2] or m[3])
        if y:
            a = pd.Timestamp(y, 3 * q - 2, 1); add(a, a + pd.offsets.QuarterEnd(0), f"{y}-Q{q}", m.span())
        else:
            vague.append(m[0])
    for m in re.finditer(r"\b(first|second|third|fourth|1st|2nd|3rd|4th) quarter(?: of)?\s*(20\d\d)?", t):
        y = int(m[2]) if m[2] else _y()
        q = ORD[m[1]]
        if y:
            a = pd.Timestamp(y, 3 * q - 2, 1); add(a, a + pd.offsets.QuarterEnd(0), f"{y}-Q{q}", m.span())
    for m in re.finditer(r"\b(first|second) half(?: of)?\s*(20\d\d)?|\bh([12])\s*(20\d\d)?", t):
        y = int(m[2] or m[4] or _y())
        h = 1 if (m[1] == "first" or m[3] == "1") else 2
        if y:
            add(pd.Timestamp(y, 1 if h == 1 else 7, 1), pd.Timestamp(y, 6 if h == 1 else 12, 30 if h == 1 else 31), f"{y}-H{h}", m.span())
    for m in re.finditer(r"\b(" + "|".join(MONTHS) + r")\b(?:\s+(20\d\d))?", t):
        if m[1] == "may" and not m[2]:
            continue                                   # "may" the verb
        y = int(m[2]) if m[2] else _y()
        if y:
            a = pd.Timestamp(y, MONTHS[m[1]], 1); add(a, a + pd.offsets.MonthEnd(0), f"{y}-{MONTHS[m[1]]:02d}", m.span())
    for m in re.finditer(r"\b(20\d\d)-(\d{2})\b(?!-)", t):
        if not any(i in used for i in range(*m.span())):
            a = pd.Timestamp(int(m[1]), int(m[2]), 1); add(a, a + pd.offsets.MonthEnd(0), m[0], m.span())
    for m in re.finditer(r"\b(20\d\d)\b", t):
        if not any(i in used for i in range(*m.span())):
            y = int(m[1]); add(pd.Timestamp(y, 1, 1), pd.Timestamp(y, 12, 31), str(y), m.span())
    return out, vague


def latest(user_texts: List[str], fn) -> Tuple[Optional[int], object]:
    """Most recent user message for which fn(text) is non-empty."""
    for i in range(len(user_texts) - 1, -1, -1):
        v = fn(user_texts[i])
        if v:
            return i, v
    return None, None


# --------------------------------------------------------------------------
# Answer claims
# --------------------------------------------------------------------------
_MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s*(million|mn|m\b|thousand|k\b|billion|bn)?", re.I)
_PCT = re.compile(r"(\d+(?:\.\d+)?)\s?(?:%|percent)", re.I)
_SCALE = {"million": 1e6, "mn": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3, "billion": 1e9, "bn": 1e9}


def _tolerance(num_text: str, scale: float) -> float:
    dec = len(num_text.split(".")[1]) if "." in num_text else 0
    return max(0.5 * 10 ** -dec * scale, 0.005) + 1e-9


def money_claims(text: str) -> List[Tuple[str, float, float]]:
    out = []
    for m in _MONEY.finditer(text):
        raw, unit = m[1].replace(",", ""), (m[2] or "").lower()
        scale = _SCALE.get(unit, 1.0)
        out.append((m[0].strip(), float(raw) * scale, _tolerance(raw, scale)))
    return out


def pct_claims(text: str) -> List[Tuple[str, float, float]]:
    return [(m[0], float(m[1]), _tolerance(m[1], 1.0)) for m in _PCT.finditer(text)]


def store_mentions(text: str, keys: List[str], labels: Dict[str, str]) -> List[Tuple[int, str, str]]:
    """(position, key, matched text) for each store mentioned by number or by name."""
    found = []
    for k in keys:
        for m in re.finditer(r"(?<![\d$.,])0*" + re.escape(k.lstrip("0")) + r"(?![\d,]|\.\d)", text):
            if re.fullmatch(r"20\d\d", k.lstrip("0")) and not re.search(r"store\s*#?\s*$", text[:m.start()], re.I):
                continue
            found.append((m.start(), k, m[0]))
        lab = (labels.get(k) or "").split(" / ")[0].strip()
        if len(lab) >= 6:
            for m in re.finditer(re.escape(lab), text, re.I):
                found.append((m.start(), k, m[0]))
    found.sort()
    dedup, seen_pos = [], set()
    for p, k, s in found:
        if not any(abs(p - q) < 3 for q in seen_pos):
            dedup.append((p, k, s)); seen_pos.add(p)
    return dedup


_RANK_WORDS = r"(ranked (?:first|1st|#?1|number one)|\bfirst\b|#\s?1\b|\btop\b(?! \d| five| ten| three)|highest|largest|led\b|leading|biggest|most)"


# --------------------------------------------------------------------------
# Main entry
# --------------------------------------------------------------------------
def verify_turn(turn: dict, results: Dict[str, dict], user_texts: List[str], data_view: str = "prepared",
                df: Optional[pd.DataFrame] = None) -> dict:
    """turn: the saved live turn; results: {rid: {tool, args, observation}} for the conversation;
    user_texts: every user message up to and including this turn."""
    base = {"verifier": VERIFIER, "verifier_sha256_16": verifier_sha(),
            "verified_at": dt.datetime.now().isoformat(timespec="seconds"), "kind": turn.get("kind")}
    kind = turn.get("kind")
    if kind in ("clarification", "partial", "error"):
        why = {"clarification": "The agent asked a clarifying question; there is no analysis answer to verify.",
               "partial": "The turn stopped without a verified answer; no figures to verify.",
               "error": "The turn ended with an error."}[kind]
        return {**base, "coverage": "not_applicable", "checks": [
            check(g, label, label, NA, "-", why) for g, label in
            [("params", "1. Parameters match what the user confirmed"), ("recompute", "2. Independent recomputation"),
             ("faithful", "3. Answer faithful to the cited result"), ("scope", "4. Scope and meaning of procurement")]]}

    fa = next((s for s in reversed(turn.get("steps", [])) if s.get("tool") == "final_answer"), None)
    fargs = json.loads(fa["arguments"]) if fa and isinstance(fa.get("arguments"), str) else (fa or {}).get("arguments") or {}
    answer = fargs.get("answer") or turn.get("text") or ""
    own_text = " ".join([answer] + list(fargs.get("limitations") or []) + list(fargs.get("assumptions") or []))
    cited = [r for r in (fargs.get("cited_result_ids") or turn.get("result_ids") or []) if r in results]
    targets = [r for r in cited if results[r]["tool"] == "aggregate_metric" and results[r]["args"].get("group_by") == "store"]

    checks: List[dict] = []
    if not targets:
        why = ("This answer cites no store ranking/total (aggregate_metric grouped by store). "
               "Verification for " + (", ".join(sorted({results[r]['tool'] for r in cited})) or "answers without cited results")
               + " is not implemented yet.")
        for g, label in [("params", "1. Parameters match what the user confirmed"), ("recompute", "2. Independent recomputation"),
                         ("faithful", "3. Answer faithful to the cited result")]:
            checks.append(check(g, label, label, NOT_CHECKED, "-", why))
    for rid in targets:
        checks += _params(rid, results[rid], user_texts)
        checks += _recompute(rid, results[rid], data_view, df)
        checks += _faithful(rid, results[rid], answer, cited)
    checks += _scope(own_text, turn.get("output") or "")
    return {**base, "coverage": "store_ranking" if targets else "partial", "verified_results": targets, "checks": checks}


# ---- 1. parameters -----------------------------------------------------------
def _params(rid: str, res: dict, user_texts: List[str]) -> List[dict]:
    G = f"1. Parameters of {rid} vs what the user stated"
    args = res["args"]
    out = []
    meth = "Own text parser over this conversation's user messages (latest message that names a metric / period wins)"
    i, mets = latest(user_texts, stated_metrics)
    ev = {"result_metric": args.get("metric"), "user_message": user_texts[i] if i is not None else None, "user_metrics": mets}
    if i is None:
        out.append(check("params.metric", G, "Metric", CANNOT, meth, "No user message names dollars, bottles or liters.", ev))
    elif len(mets) > 1:
        out.append(check("params.metric", G, "Metric", CANNOT, meth, f"The latest message naming a metric mentions several ({', '.join(mets)}).", ev))
    elif mets[0] == args.get("metric"):
        out.append(check("params.metric", G, "Metric", PASS, meth, f"User asked for {mets[0]}; {rid} used {args.get('metric')}.", ev))
    else:
        out.append(check("params.metric", G, "Metric", FAIL, meth, f"User asked for {mets[0]} but {rid} used {args.get('metric')}.", ev))

    rp = parse_period_arg(args.get("period"))
    all_years = sorted({int(y) for t in user_texts for y in re.findall(r"\b(20\d\d)\b", t)})
    dy = all_years[0] if len(all_years) == 1 else None
    i, per = latest(user_texts, lambda t: stated_periods(t, dy)[0] or stated_periods(t, dy)[1])
    ps, vague = stated_periods(user_texts[i], dy) if i is not None else ([], [])
    ev = {"result_period": args.get("period"), "user_message": user_texts[i] if i is not None else None,
          "user_periods": [p[2] for p in ps], "vague_phrases": vague,
          "year_from_earlier_message": dy}
    if rp is None:
        out.append(check("params.period", G, "Period", CANNOT, meth, f"Could not read the result's period {args.get('period')!r}.", ev))
    elif i is None:
        out.append(check("params.period", G, "Period", CANNOT, meth, "No user message states a calendar period.", ev))
    elif vague and not ps:
        out.append(check("params.period", G, "Period", CANNOT, meth, f"The user's period is not a calendar period ({', '.join(vague)}).", ev))
    elif len({(a, b) for a, b, _ in ps}) > 1:
        same = any((a, b) == rp for a, b, _ in ps)
        out.append(check("params.period", G, "Period", CANNOT, meth,
                         f"The user's message states several periods ({', '.join(p[2] for p in ps)}); "
                         + ("the result's period is one of them, but which one was meant is not determinable." if same else "none equals the result's period."), ev))
    elif (ps[0][0], ps[0][1]) == rp:
        out.append(check("params.period", G, "Period", PASS, meth, f"User stated {ps[0][2]}; {rid} covers the same dates ({rp[0].date()} to {rp[1].date()}).", ev))
    else:
        out.append(check("params.period", G, "Period", FAIL, meth, f"User stated {ps[0][2]} but {rid} covers {rp[0].date()} to {rp[1].date()}.", ev))

    asks_store = any(re.search(r"\b(store|shop|outlet|location|retailer)s?\b", t, re.I) for t in user_texts)
    out.append(check("params.group", G, "Grouping", PASS if asks_store else CANNOT,
                     "User messages mention stores; result grouped by store",
                     f"{rid} is grouped by store" + ("; the user asked about stores." if asks_store else "; no user message mentions stores."),
                     {"group_by": args.get("group_by"), "top_n": args.get("top_n"), "filters": args.get("filters")}))
    return out


# ---- 2. independent recomputation -----------------------------------------------
def _recompute(rid: str, res: dict, data_view: str, df: Optional[pd.DataFrame]) -> List[dict]:
    G = f"2. Independent recomputation of {rid}"
    meth = ("pandas reads data/iowa_2025_20_stores_prepared.csv directly (no agent code), filters the period, "
            "sums the metric by store_no, ranks by value then store number")
    args, obs = res["args"], res["observation"]
    names = ["Ranking", "Amounts", "Total", "Shares"]
    if data_view != "prepared" and df is None:
        return [check(f"recompute.{n.lower()}", G, n, CANNOT, meth, f"Data view {data_view!r} is not the prepared CSV.") for n in names]
    if args.get("metric") not in METRIC_COL or parse_period_arg(args.get("period")) is None:
        return [check(f"recompute.{n.lower()}", G, n, CANNOT, meth, "Metric or period of the result is not recognised.") for n in names]
    bad_f = [c for c in (args.get("filters") or {}) if c not in FILTERABLE]
    if bad_f:
        return [check(f"recompute.{n.lower()}", G, n, CANNOT, meth, f"Filters {bad_f} not supported by the verifier.") for n in names]
    ind = recompute(df if df is not None else load_prepared(), args["metric"], args["period"], args.get("filters"))
    t = ind["table"]
    rows = obs.get("table") or []
    n = len(rows)
    out = []

    ours = list(t["store_no"].head(n))
    theirs = [str(r.get("key")) for r in rows]
    ev = {"result": theirs, "independent": ours, "rows_compared": n, "rows_in_full_ranking": len(t)}
    if not n:
        out.append(check("recompute.ranking", G, "Ranking", CANNOT, meth, f"{rid} has no table.", ev))
    elif ours == theirs:
        out.append(check("recompute.ranking", G, "Ranking", PASS, meth, f"All {n} ranked stores in {rid} are in the same order as the independent ranking.", ev))
    else:
        k = next(i for i, (a, b) in enumerate(zip(ours, theirs)) if a != b)
        out.append(check("recompute.ranking", G, "Ranking", FAIL, meth, f"Position {k + 1}: {rid} has {theirs[k]}, independent ranking has {ours[k]}.", ev))

    by = dict(zip(t["store_no"], t["sum"]))
    diffs = [{"store": r["key"], "result": r.get("value"), "independent": round(by.get(str(r["key"]), float("nan")), 2)}
             for r in rows if not (str(r["key"]) in by and abs(by[str(r["key"])] - float(r.get("value") or 0)) <= 0.01)]
    out.append(check("recompute.amounts", G, "Amounts", PASS if n and not diffs else (CANNOT if not n else FAIL),
                     meth + "; tolerance $0.01 per store",
                     f"{n - len(diffs)} of {n} store amounts match within $0.01." if n else "No table to compare.",
                     {"mismatches": diffs[:5]}))

    tot_ok = obs.get("total") is not None and abs(float(obs["total"]) - ind["total"]) <= 0.01
    rows_ok = obs.get("rows_used") == ind["rows_used"]
    tn = args.get("top_n")
    tn_ind = float(t["sum"].head(tn).sum()) if tn else None
    tn_ok = (not tn) or (obs.get("top_n_total") is not None and abs(float(obs["top_n_total"]) - tn_ind) <= 0.01)
    out.append(check("recompute.total", G, "Total", PASS if tot_ok and rows_ok and tn_ok else FAIL,
                     meth + "; total and top-N total within $0.01, rows used exact",
                     "Total, rows used" + (" and top-N total" if tn else "") + (" match." if tot_ok and rows_ok and tn_ok else " do not all match."),
                     {"total": [obs.get("total"), round(ind["total"], 2)], "rows_used": [obs.get("rows_used"), ind["rows_used"]],
                      **({"top_n_total": [obs.get("top_n_total"), round(tn_ind, 2)]} if tn else {}), "_order": "[result, independent]"}))

    sh = dict(zip(t["store_no"], t["share_pct"]))
    sdiff = [{"store": r["key"], "result": r.get("share_pct"), "independent": round(sh.get(str(r["key"]), float("nan")), 4)}
             for r in rows if r.get("share_pct") is not None and not abs(sh.get(str(r["key"]), 1e9) - float(r["share_pct"])) <= 0.01]
    tn_sh = tn_ind / ind["total"] * 100 if tn and ind["total"] else None
    tn_sh_ok = (not tn) or (obs.get("top_n_share_pct") is not None and abs(float(obs["top_n_share_pct"]) - tn_sh) <= 0.01)
    has_sh = any(r.get("share_pct") is not None for r in rows)
    out.append(check("recompute.shares", G, "Shares", (PASS if not sdiff and tn_sh_ok else FAIL) if has_sh else CANNOT,
                     meth + "; share = store amount / filtered total, tolerance 0.01 percentage points",
                     (f"All {n} store shares" + (" and the top-N share" if tn else "") + " match." if not sdiff and tn_sh_ok
                      else "Some shares do not match.") if has_sh else f"{rid} reports no shares.",
                     {"mismatches": sdiff[:5], **({"top_n_share_pct": [obs.get("top_n_share_pct"), round(tn_sh, 4)]} if tn else {})}))
    return out


# ---- 3. faithfulness --------------------------------------------------------------
def _faithful(rid: str, res: dict, answer: str, cited: List[str]) -> List[dict]:
    G = f"3. Answer faithful to {rid}"
    obs = res["observation"]
    rows = obs.get("table") or []
    keys = [str(r["key"]) for r in rows]
    labels = {str(r["key"]): str(r.get("label") or "") for r in rows}
    rank = {k: i + 1 for i, k in enumerate(keys)}
    out = []

    out.append(check("faithful.cited", G, "Cites the result", PASS if rid in cited else FAIL,
                     "final_answer.cited_result_ids contains the result",
                     f"The answer cites {rid}." if rid in cited else f"The answer does not cite {rid}.", {"cited": cited}))

    # $ amounts: must equal a value in the result (store amount, total, top-N total) or a difference of two
    vals = {f"{k} amount": float(r["value"]) for k, r in zip(keys, rows) if r.get("value") is not None}
    for f in ("total", "top_n_total"):
        if obs.get(f) is not None:
            vals[f] = float(obs[f])
    diffs = {f"{a} - {b}": vals[a] - vals[b] for a in vals for b in vals if a != b and vals[a] > vals[b]}
    ok, bad = [], []
    for txt, v, tol in money_claims(answer):
        hit = next((n for n, x in vals.items() if abs(x - v) <= tol), None) or \
              next((f"difference {n}" for n, x in diffs.items() if abs(x - v) <= tol), None)
        (ok if hit else bad).append({"claim": txt, "matches": hit} if hit else {"claim": txt, "value": v})
    meth = "Every $ amount in the answer must equal a value in the result (store amount, total, top-N total, or a difference of two), allowing only the rounding the answer shows"
    if not ok and not bad:
        out.append(check("faithful.amounts", G, "Dollar amounts", NA if res["args"].get("metric") != "dollars" else CANNOT, meth,
                         "The answer quotes no dollar amounts.", None))
    else:
        out.append(check("faithful.amounts", G, "Dollar amounts", FAIL if bad else PASS, meth,
                         f"{len(bad)} amount(s) not found in {rid}." if bad else f"All {len(ok)} amount(s) match {rid}.",
                         {"matched": ok, "unmatched": bad}))

    # percentages
    shares = {f"{k} share": float(r["share_pct"]) for k, r in zip(keys, rows) if r.get("share_pct") is not None}
    if obs.get("top_n_share_pct") is not None:
        shares["top-N share"] = float(obs["top_n_share_pct"])
    ok, bad = [], []
    for txt, v, tol in pct_claims(answer):
        hit = next((n for n, x in shares.items() if abs(x - v) <= tol), None)
        (ok if hit else bad).append({"claim": txt, "matches": hit} if hit else {"claim": txt})
    meth = "Every percentage in the answer must equal a share in the result, allowing only the rounding the answer shows"
    out.append(check("faithful.shares", G, "Percentages", (FAIL if bad else PASS) if (ok or bad) else NA, meth,
                     (f"{len(bad)} percentage(s) not found in {rid}." if bad else f"All {len(ok)} percentage(s) match {rid}.")
                     if (ok or bad) else "The answer quotes no percentages.", {"matched": ok, "unmatched": bad} if (ok or bad) else None))

    # stores and rank words
    ments = store_mentions(answer, keys, labels)
    meth = ("Store numbers/names in the answer must be stores in the result; a store described as first/top/highest "
            "must be rank 1; explicit ordinals (second, third ...) must match the rank; stores listed in sequence must follow rank order")
    if not ments:
        out.append(check("faithful.ranking", G, "Stores and ranking", CANNOT, meth, "The answer names no store from the result.", None))
    else:
        problems, notes = [], []
        for pos, k, s in ments:
            before = answer[max(0, pos - 60):pos].lower()
            after = answer[pos:pos + 80].lower()
            window = before[-40:] + " " + after
            m_ord = re.search(r"\b(second|third|fourth|fifth|2nd|3rd|4th|5th)\b", after[:60])
            ord_map = {"second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5}
            if m_ord and rank[k] != ord_map[m_ord[1]]:
                problems.append(f"{s} is called {m_ord[1]} but is rank {rank[k]} in {rid}")
            elif re.search(_RANK_WORDS, window) and pos == ments[0][0] and rank[k] != 1:
                problems.append(f"{s} is described as top/first but is rank {rank[k]} in {rid}")
            else:
                notes.append(f"{s} = rank {rank[k]}")
        seq = [rank[k] for _, k, _ in ments]
        if len(seq) > 1 and seq != sorted(seq):
            problems.append(f"stores are mentioned in the order of ranks {seq}, not in rank order")
        out.append(check("faithful.ranking", G, "Stores and ranking", FAIL if problems else PASS, meth,
                         "; ".join(problems) if problems else f"{len(ments)} store mention(s) agree with the ranking in {rid}.",
                         {"mentions": [{"text": s, "store": k, "rank_in_result": rank[k]} for _, k, s in ments], "problems": problems}))
    return out


# ---- 4. scope and meaning ----------------------------------------------------------
SCOPE_RX = r"\b20 (?:included |selected |sampled )?stores\b|included stores|not statewide|not (?:all of )?iowa|only (?:these|the) (?:20 )?stores|subset of stores"
# The word "procurement" alone names the measure; it does not explain it. Meaning = who buys from whom,
# or what it is not (consumer sales, profit).
MEANING_RX = (r"state sales to (?:licensed )?retail|sales (?:by the state )?to (?:licensed )?retailers|"
              r"(?:bought|purchased?) from the state|wholesale|"
              r"not (?:\w+ )?(?:consumer|retail|shelf|customer) (?:sales|demand|spending|revenue)|not (?:retail )?sales to consumers|"
              r"(?:retailer|store)s?'? (?:procurement|purchases?) from the state")


def _scope(own_text: str, output: str) -> List[dict]:
    G = "4. Scope and meaning stated by the agent"
    meth = "Searches the agent's own answer text, assumptions and limitations (not the caveats Python appends)"
    out = []
    for cid, name, rx, code in [("scope.scope", "Data scope (20 included stores, not statewide)", SCOPE_RX, "SCOPE_20_STORES"),
                                ("scope.meaning", "Meaning of the figures (procurement = state sales to retailers, not consumer sales)",
                                 MEANING_RX, "PROCUREMENT_NOT_CONSUMER_SALES")]:
        m = re.search(rx, own_text, re.I)
        term_only = code == "PROCUREMENT_NOT_CONSUMER_SALES" and not m and re.search(r"procure", own_text, re.I)
        py = code in output or {"SCOPE_20_STORES": "not statewide totals", "PROCUREMENT_NOT_CONSUMER_SALES": "not consumer sales"}[code] in output
        ev = {"matched_phrase": m[0] if m else None, "python_caveat_in_output": py}
        if m:
            out.append(check(cid, G, name, PASS, meth, f"The agent states it: “{m[0]}”.", ev))
        else:
            out.append(check(cid, G, name, FAIL, meth,
                             ("The agent uses the word “procurement” but does not say what it means "
                              "(state sales to licensed retailers, not consumer sales)." if term_only
                              else "The agent's own text does not state this.")
                             + (" Python's attached caveat does show it in the full output." if py else " No Python caveat for it either."), ev))
    return out


# --------------------------------------------------------------------------
# Backfill: verify an already-saved live conversation (offline, no API)
# --------------------------------------------------------------------------
def verify_record_file(path: Path, overwrite: bool = False) -> Path:
    """Write <id>.verification.json next to a saved live record. The record itself is only read."""
    path = Path(path)
    out = path.with_name(path.stem + ".verification.json")
    if out.exists() and not overwrite:
        raise FileExistsError(f"{out} exists (use --overwrite)")
    rec = json.loads(path.read_text())
    turns = rec.get("turns", [])
    vs = []
    for i, t in enumerate(turns):
        v = verify_turn(t, rec.get("results", {}), [x["user"] for x in turns[:i + 1]], rec.get("data_view", "prepared"))
        v["turn_index"] = i
        v["backfilled"] = True
        vs.append(v)
    out.write_text(json.dumps({"conversation_id": rec.get("conversation_id"),
                               "note": "Answer verification, kept separate from the conversation record; "
                                       "the agent's answers are not modified. Backfilled offline from the saved record.",
                               "turns": vs}, ensure_ascii=False, indent=1, default=str))
    return out


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Verify saved live conversations offline (no API calls).")
    ap.add_argument("records", nargs="+", help="live_runs/<date>/<id>.json files")
    ap.add_argument("--overwrite", action="store_true")
    a = ap.parse_args()
    for f in a.records:
        if f.endswith(".verification.json"):
            continue
        print("wrote", verify_record_file(Path(f), a.overwrite))
