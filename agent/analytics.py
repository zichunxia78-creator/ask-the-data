"""Reusable, LLM-free analysis functions.

Every rule from docs/analysis_rules.md that can be checked mechanically is
enforced here, so it holds no matter what the language model asks for:

* calendar periods only; out-of-coverage periods raise UNAVAILABLE_PERIOD
  (never a total of 0)
* signed sums (negative rows kept and flagged)
* rows missing the metric are excluded and counted, never imputed
* missing group labels form an explicit "Unknown" group so totals reconcile
* percentage change is None when the baseline is zero
* regression uses finite positive pairs and refuses when its gates fail

Functions return dataclasses holding full pandas results. Truncating them
for the model is the tool layer's job (stage 2), not this module's.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression

from agent.data import DATE_COLUMN

# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------
INVALID_ARGUMENT = "INVALID_ARGUMENT"
NOT_FOUND = "NOT_FOUND"
UNAVAILABLE_PERIOD = "UNAVAILABLE_PERIOD"
GATE_FAILED = "GATE_FAILED"
NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"


class AnalysisError(Exception):
    """A structured, expected failure. The tool layer turns it into JSON."""

    def __init__(self, code: str, message: str, hint: str = "", details: Optional[dict] = None,
                 computed: Optional[dict] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details or {}
        # Numbers Python itself computed from the data while failing (e.g. a regression gate's
        # row counts). This structured field - not the message or details text - is the only
        # part of a failed observation the answer-grounding check may use as a source.
        self.computed = computed

    def to_dict(self) -> dict:
        out = {"ok": False, "error_code": self.code, "message": self.message,
               "hint": self.hint, "details": self.details}
        if self.computed:
            out["computed"] = self.computed
        return out


# --------------------------------------------------------------------------
# Vocabulary the tools accept
# --------------------------------------------------------------------------
UNKNOWN_LABEL = "Unknown"

METRICS = {
    "dollars": "sales_dollars",
    "bottles": "sales_bottles",
    "liters": "sales_liters",
}
# Descriptive statistics may also summarise recorded per-bottle prices.
DESCRIBE_METRICS = {
    **METRICS,
    "retail_price": "state_bottle_retail",
    "cost": "state_bottle_cost",
}

# group name -> (key column, display-label column or None)
CATEGORICAL_GROUPS = {
    "store": ("store_no", "store_name"),
    "county": ("county_name", None),
    "city": ("store_city", None),
    "category": ("category_name", None),
    "vendor": ("vendor_number", "vendor_name"),
    "item": ("item_no", "im_desc"),
}
TIME_GROUPS = ("quarter", "month")

FILTERABLE_COLUMNS = ("store_no", "county_name", "store_city", "category_name",
                      "vendor_number", "item_no")

# lookup column -> key column returned alongside the match
LOOKUP_COLUMNS = {
    "store_no": "store_no", "store_name": "store_no",
    "county_name": "county_name", "store_city": "store_city",
    "category_name": "category_name",
    "vendor_number": "vendor_number", "vendor_name": "vendor_number",
    "item_no": "item_no", "im_desc": "item_no",
}

Coverage = Tuple[pd.Timestamp, pd.Timestamp]


def resolve_metric(metric: str, allowed: Mapping[str, str] = METRICS) -> str:
    if metric in allowed:
        return allowed[metric]
    if metric in allowed.values():
        return metric
    raise AnalysisError(INVALID_ARGUMENT, f"Unsupported metric {metric!r}.",
                        hint=f"Use one of {sorted(allowed)}.")


# --------------------------------------------------------------------------
# Periods and coverage
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Period:
    start: pd.Timestamp
    end: pd.Timestamp  # inclusive
    label: str


_YEAR = re.compile(r"^(\d{4})$")
_QUARTER_A = re.compile(r"^(\d{4})[-\s]?Q([1-4])$", re.I)
_QUARTER_B = re.compile(r"^Q([1-4])[-\s]?(\d{4})$", re.I)
_MONTH = re.compile(r"^(\d{4})-(\d{2})$")
_RANGE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*(?:/|\.\.|to)\s*(\d{4}-\d{2}-\d{2})$", re.I)
PERIOD_FORMATS = "'2025', '2025-Q2', '2025-05', or '2025-04-01/2025-06-30'"


def parse_period(spec: str) -> Period:
    """Parse a calendar period. Fiscal periods are refused, not guessed."""
    if not isinstance(spec, str) or not spec.strip():
        raise AnalysisError(INVALID_ARGUMENT, "Period must be a non-empty string.",
                            hint=f"Use {PERIOD_FORMATS}.")
    s = spec.strip()
    if re.search(r"(?<![A-Za-z])F\.?Y(?![A-Za-z])|fiscal", s, re.I):  # "FY2025", "FY 25", "fiscal Q2"
        raise AnalysisError(
            NEEDS_CLARIFICATION, f"Fiscal period {s!r} is not mapped to calendar dates.",
            hint="Ask the user which fiscal calendar applies, then pass an explicit date range.")
    if m := _YEAR.match(s):
        y = int(m.group(1))
        return Period(pd.Timestamp(y, 1, 1), pd.Timestamp(y, 12, 31), f"{y}")
    if (m := _QUARTER_A.match(s)) or (m := _QUARTER_B.match(s)):
        y, q = (int(m.group(1)), int(m.group(2))) if m.re is _QUARTER_A else (int(m.group(2)), int(m.group(1)))
        start = pd.Timestamp(y, 3 * q - 2, 1)
        return Period(start, start + pd.offsets.QuarterEnd(0), f"{y}-Q{q}")
    if m := _MONTH.match(s):
        y, mo = int(m.group(1)), int(m.group(2))
        if not 1 <= mo <= 12:
            raise AnalysisError(INVALID_ARGUMENT, f"Invalid month in {s!r}.", hint=f"Use {PERIOD_FORMATS}.")
        start = pd.Timestamp(y, mo, 1)
        return Period(start, start + pd.offsets.MonthEnd(0), f"{y}-{mo:02d}")
    if m := _RANGE.match(s):
        try:
            a, b = pd.Timestamp(m.group(1)), pd.Timestamp(m.group(2))
        except ValueError as exc:
            raise AnalysisError(INVALID_ARGUMENT, f"Invalid date in {s!r}: {exc}",
                                hint=f"Use {PERIOD_FORMATS}.") from None
        if a > b:
            raise AnalysisError(INVALID_ARGUMENT, f"Period start is after end in {s!r}.")
        return Period(a, b, f"{a.date()}/{b.date()}")
    raise AnalysisError(INVALID_ARGUMENT, f"Unrecognised period {s!r}.", hint=f"Use {PERIOD_FORMATS}.")


def _coverage_of(df: pd.DataFrame, coverage: Optional[Coverage]) -> Optional[Coverage]:
    if coverage is not None:
        return coverage
    if DATE_COLUMN in df and df[DATE_COLUMN].notna().any():
        return df[DATE_COLUMN].min(), df[DATE_COLUMN].max()
    return None


def check_coverage(period: Period, coverage: Coverage) -> dict:
    """Classify a requested period against the dataset's declared coverage."""
    cov_start, cov_end = coverage
    info = {"period": period.label, "coverage_start": str(cov_start.date()),
            "coverage_end": str(cov_end.date())}
    if period.end < cov_start or period.start > cov_end:
        info["status"] = "unavailable"
    elif period.start >= cov_start and period.end <= cov_end:
        info["status"] = "covered"
    else:
        info["status"] = "partial"
        info["covered_start"] = str(max(period.start, cov_start).date())
        info["covered_end"] = str(min(period.end, cov_end).date())
    return info


# --------------------------------------------------------------------------
# Filtering
# --------------------------------------------------------------------------
@dataclass
class FilterInfo:
    rows_before: int
    rows_after: int
    period: Optional[str] = None
    coverage: Optional[dict] = None
    filters: Dict[str, List[str]] = field(default_factory=dict)


def apply_filters(df: pd.DataFrame, period: Optional[str] = None,
                  filters: Optional[Mapping[str, Sequence[str]]] = None,
                  coverage: Optional[Coverage] = None) -> Tuple[pd.DataFrame, FilterInfo]:
    """Shared filter used by every analysis function.

    * ``period`` must be inside coverage; otherwise UNAVAILABLE_PERIOD.
    * ``filters`` maps a whitelisted column to accepted text values. A value
      that never occurs in the column is NOT_FOUND (likely a typo or a wrong
      identifier), which is different from an in-coverage empty result.
    """
    info = FilterInfo(rows_before=len(df), rows_after=len(df))
    mask = pd.Series(True, index=df.index)

    if period is not None:
        p = parse_period(period)
        if DATE_COLUMN not in df:
            raise AnalysisError(INVALID_ARGUMENT, "This dataset has no order dates, so it cannot be filtered by period.")
        cov = _coverage_of(df, coverage)
        cov_info = check_coverage(p, cov)
        info.period, info.coverage = p.label, cov_info
        if cov_info["status"] == "unavailable":
            raise AnalysisError(
                UNAVAILABLE_PERIOD,
                f"No records exist for {p.label}: the data covers {cov_info['coverage_start']} "
                f"to {cov_info['coverage_end']}. This is unavailable data, not zero activity.",
                hint="Tell the user the period is outside coverage and ask for data or a different period.",
                details=cov_info)
        mask &= df[DATE_COLUMN].between(p.start, p.end)

    for col, values in (filters or {}).items():
        if col not in FILTERABLE_COLUMNS:
            raise AnalysisError(INVALID_ARGUMENT, f"Cannot filter on {col!r}.",
                                hint=f"Filterable columns: {list(FILTERABLE_COLUMNS)}.")
        if col not in df:
            raise AnalysisError(INVALID_ARGUMENT, f"Column {col!r} is not in this dataset.")
        if isinstance(values, str):
            values = [values]
        values = [str(v) for v in values]
        if not values:
            raise AnalysisError(INVALID_ARGUMENT, f"Filter on {col!r} has no values.")
        present = set(df[col].dropna().unique())
        missing = [v for v in values if v not in present]
        if missing:
            raise AnalysisError(NOT_FOUND, f"{col} value(s) {missing} do not occur in the data.",
                                hint="Use lookup_values to find exact identifiers. "
                                     "Identifiers are text; keep leading zeros.",
                                details={"column": col, "not_found": missing})
        mask &= df[col].isin(values)
        info.filters[col] = values

    out = df[mask]
    info.rows_after = len(out)
    return out, info


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------
@dataclass
class AggregateResult:
    metric: str
    metric_column: str
    group_by: Optional[str]
    filter_info: FilterInfo
    rows_matched: int
    rows_used: int
    rows_excluded_missing_metric: int
    negative_rows: int
    total: Optional[float]
    table: Optional[pd.DataFrame]
    top_n: Optional[int] = None
    top_n_total: Optional[float] = None
    top_n_share_pct: Optional[float] = None
    caveats: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return self.rows_matched == 0


def _nullable(values: Sequence[Optional[float]]) -> pd.Series:
    """Object column so 'undefined' stays None instead of becoming NaN."""
    return pd.Series([None if v is None else float(v) for v in values], dtype=object)


def pct_change(new: float, old: float) -> Optional[float]:
    """(new - old) / old * 100, undefined (None) when old is zero or missing."""
    if old is None or new is None or pd.isna(old) or pd.isna(new) or old == 0:
        return None
    return (new - old) / old * 100.0


def _time_key(dates: pd.Series, grain: str) -> pd.Series:
    if grain == "quarter":
        key = dates.dt.year.astype("Int64").astype(str) + "-Q" + dates.dt.quarter.astype("Int64").astype(str)
    else:
        key = dates.dt.strftime("%Y-%m")
    return key.where(dates.notna(), UNKNOWN_LABEL)


def _expected_time_keys(period: Period, grain: str) -> List[str]:
    if grain == "quarter":
        starts = pd.date_range(period.start.to_period("Q").start_time, period.end, freq="QS")
        return [f"{d.year}-Q{d.quarter}" for d in starts]
    starts = pd.date_range(period.start.to_period("M").start_time, period.end, freq="MS")
    return [d.strftime("%Y-%m") for d in starts]


def _most_common_label(df: pd.DataFrame, key: pd.Series, label_col: str) -> Tuple[pd.Series, List[str]]:
    """Most frequent display label per key, plus keys that carry >1 label."""
    pairs = pd.DataFrame({"key": key, "label": df[label_col]}).dropna(subset=["label"])
    counts = pairs.groupby(["key", "label"]).size().reset_index(name="n")
    counts = counts.sort_values(["key", "n", "label"], ascending=[True, False, True])
    best = counts.drop_duplicates("key").set_index("key")["label"]
    multi = counts.groupby("key").size()
    return best, sorted(multi[multi > 1].index.astype(str))


def _group_key(df: pd.DataFrame, group_by: str) -> pd.Series:
    if group_by in TIME_GROUPS:
        if DATE_COLUMN not in df:
            raise AnalysisError(INVALID_ARGUMENT, f"Cannot group by {group_by}: no order dates.")
        return _time_key(df[DATE_COLUMN], group_by)
    if group_by not in CATEGORICAL_GROUPS:
        raise AnalysisError(INVALID_ARGUMENT, f"Unsupported group_by {group_by!r}.",
                            hint=f"Use one of {sorted(CATEGORICAL_GROUPS) + list(TIME_GROUPS)}.")
    col = CATEGORICAL_GROUPS[group_by][0]
    if col not in df:
        raise AnalysisError(INVALID_ARGUMENT, f"Column {col!r} needed for group_by={group_by!r} is not in this dataset.")
    return df[col].fillna(UNKNOWN_LABEL).astype(str)


def aggregate(df: pd.DataFrame, metric: str, group_by: Optional[str] = None,
              period: Optional[str] = None, filters: Optional[Mapping[str, Sequence[str]]] = None,
              top_n: Optional[int] = None, coverage: Optional[Coverage] = None) -> AggregateResult:
    """Signed sum of a metric, optionally grouped.

    Categorical groups are ranked by value (ties broken by key) and carry
    share_pct of the same filtered total. Time groups are chronological and
    carry change_abs / change_pct versus the previous period present.
    """
    col = resolve_metric(metric)
    if col not in df:
        raise AnalysisError(INVALID_ARGUMENT, f"Column {col!r} is not in this dataset.")
    if top_n is not None:
        if group_by is None or group_by in TIME_GROUPS:
            raise AnalysisError(INVALID_ARGUMENT, "top_n requires a categorical group_by (e.g. store, county).")
        if not isinstance(top_n, int) or isinstance(top_n, bool) or top_n < 1:
            raise AnalysisError(INVALID_ARGUMENT, "top_n must be a positive integer.")

    sub, finfo = apply_filters(df, period=period, filters=filters, coverage=coverage)
    values = sub[col]
    usable = values.notna() & np.isfinite(values.astype(float))
    valid = sub[usable]

    res = AggregateResult(
        metric=metric, metric_column=col, group_by=group_by, filter_info=finfo,
        rows_matched=len(sub), rows_used=len(valid),
        rows_excluded_missing_metric=int((~usable).sum()),
        negative_rows=int((valid[col] < 0).sum()),
        total=float(valid[col].sum()) if len(valid) else None,
        table=None, top_n=top_n)

    if finfo.coverage and finfo.coverage["status"] == "partial":
        res.caveats.append("PARTIAL_PERIOD_COVERAGE")
    if res.rows_excluded_missing_metric:
        res.caveats.append("MISSING_METRIC_EXCLUDED")
    if res.negative_rows:
        res.caveats.append("NEGATIVE_VALUES_INCLUDED")
    if col == "sales_liters" and "sales_bottles" in valid:
        zero_vol = int(((valid[col] == 0) & (valid["sales_bottles"] != 0)).sum())
        if zero_vol:
            res.caveats.append("ZERO_VOLUME_ROWS")
            res.notes.append(f"{zero_vol} rows record zero liters despite nonzero bottles.")

    if res.empty:
        res.caveats.append("EMPTY_IN_COVERAGE")
        res.notes.append("No records match these filters inside the covered period. "
                         "This is an empty result, not proof of zero real-world activity.")
        return res
    if group_by is None:
        return res

    key = _group_key(valid, group_by)
    grouped = valid.groupby(key, sort=False)[col].agg(value="sum", rows="size")
    grouped.index.name = "key"
    table = grouped.reset_index()

    if group_by in TIME_GROUPS:
        table = table.sort_values("key", kind="stable").reset_index(drop=True)
        prev = table["value"].shift(1)
        table["change_abs"] = _nullable([n - o if pd.notna(o) else None for n, o in zip(table["value"], prev)])
        table["change_pct"] = _nullable([pct_change(n, o) for n, o in zip(table["value"], prev)])
        if period is not None:
            expected = _expected_time_keys(parse_period(period), group_by)
            absent = [k for k in expected if k not in set(table["key"])]
            if absent:
                res.caveats.append("PERIODS_WITHOUT_RECORDS")
                res.notes.append(f"No records in {absent}; changes are versus the previous period present.")
    else:
        table = table.sort_values(["value", "key"], ascending=[False, True], kind="stable").reset_index(drop=True)
        table["share_pct"] = table["value"] / res.total * 100.0 if res.total else _nullable([None] * len(table))
        label_col = CATEGORICAL_GROUPS[group_by][1]
        if label_col and label_col in valid:
            labels, multi = _most_common_label(valid, key, label_col)
            table.insert(1, "label", table["key"].map(labels))
            if multi:
                res.caveats.append("MULTIPLE_LABELS_PER_KEY")
                res.notes.append(f"{len(multi)} {group_by} key(s) have more than one recorded "
                                 f"{label_col}; grouped by key, showing the most frequent label.")
        if top_n is not None:
            head = table.head(top_n)
            res.top_n_total = float(head["value"].sum())
            res.top_n_share_pct = res.top_n_total / res.total * 100.0 if res.total else None
            if len(table) > top_n and table["value"].iloc[top_n - 1] == table["value"].iloc[top_n]:
                res.caveats.append("TIE_AT_TOP_N_BOUNDARY")

    if (table["key"] == UNKNOWN_LABEL).any():
        res.caveats.append("UNKNOWN_GROUP_PRESENT")
    res.table = table
    return res


@dataclass
class ComparisonResult:
    metric: str
    group_by: Optional[str]
    period_a: AggregateResult
    period_b: AggregateResult
    change_abs: float
    change_pct: Optional[float]
    table: Optional[pd.DataFrame]
    caveats: List[str] = field(default_factory=list)


def compare_periods(df: pd.DataFrame, metric: str, period_a: str, period_b: str,
                    group_by: Optional[str] = None,
                    filters: Optional[Mapping[str, Sequence[str]]] = None,
                    coverage: Optional[Coverage] = None) -> ComparisonResult:
    """Change from period_a (baseline) to period_b, optionally decomposed by group.

    contribution_pct is an arithmetic share of the total change, not a cause.
    Either period being outside coverage raises UNAVAILABLE_PERIOD; we never
    substitute a different comparison (e.g. QoQ for YoY).
    """
    if group_by in TIME_GROUPS:
        raise AnalysisError(INVALID_ARGUMENT, "compare_periods takes a categorical group_by.")
    a = aggregate(df, metric, group_by, period_a, filters, coverage=coverage)
    b = aggregate(df, metric, group_by, period_b, filters, coverage=coverage)
    ta, tb = a.total or 0.0, b.total or 0.0
    change = tb - ta
    caveats = sorted(set(a.caveats) | set(b.caveats) | {"DECOMPOSITION_NOT_CAUSAL"})
    table = None
    if group_by is not None:
        ga = a.table.set_index("key")["value"] if a.table is not None else pd.Series(dtype=float)
        gb = b.table.set_index("key")["value"] if b.table is not None else pd.Series(dtype=float)
        table = pd.DataFrame({"value_a": ga, "value_b": gb}).fillna(0.0)
        # Reset to a 0..n index *before* adding _nullable columns, which carry a
        # 0..n index; otherwise pandas aligns them against store keys -> all NaN.
        table = table.rename_axis("key").reset_index()
        table["change_abs"] = table["value_b"] - table["value_a"]
        table["change_pct"] = _nullable([pct_change(n, o) for n, o in zip(table["value_b"], table["value_a"])])
        table["contribution_pct"] = table["change_abs"] / change * 100.0 if change else _nullable([None] * len(table))
        table = table.reindex(table["change_abs"].abs().sort_values(ascending=False).index).reset_index(drop=True)
    return ComparisonResult(metric=metric, group_by=group_by, period_a=a, period_b=b,
                            change_abs=change, change_pct=pct_change(tb, ta),
                            table=table, caveats=caveats)


# --------------------------------------------------------------------------
# Descriptive statistics
# --------------------------------------------------------------------------
def _stats(s: pd.Series) -> dict:
    s_valid = s.dropna()
    out = {"count": int(len(s_valid)), "missing": int(s.isna().sum())}
    if len(s_valid):
        out.update(mean=float(s_valid.mean()), median=float(s_valid.median()),
                   std=float(s_valid.std(ddof=1)) if len(s_valid) > 1 else None,
                   min=float(s_valid.min()), p25=float(s_valid.quantile(0.25)),
                   p75=float(s_valid.quantile(0.75)), max=float(s_valid.max()),
                   negative=int((s_valid < 0).sum()), zero=int((s_valid == 0).sum()))
    return out


@dataclass
class DescribeResult:
    metric: str
    metric_column: str
    filter_info: FilterInfo
    overall: dict
    table: Optional[pd.DataFrame] = None
    caveats: List[str] = field(default_factory=list)


def describe_metric(df: pd.DataFrame, metric: str, group_by: Optional[str] = None,
                    period: Optional[str] = None,
                    filters: Optional[Mapping[str, Sequence[str]]] = None,
                    coverage: Optional[Coverage] = None) -> DescribeResult:
    """Per-record descriptive statistics (count, missing, mean, median, ...)."""
    col = resolve_metric(metric, DESCRIBE_METRICS)
    if col not in df:
        raise AnalysisError(INVALID_ARGUMENT, f"Column {col!r} is not in this dataset.")
    sub, finfo = apply_filters(df, period=period, filters=filters, coverage=coverage)
    res = DescribeResult(metric=metric, metric_column=col, filter_info=finfo, overall=_stats(sub[col]))
    if res.overall["missing"]:
        res.caveats.append("MISSING_METRIC_EXCLUDED")
    if res.overall.get("negative"):
        res.caveats.append("NEGATIVE_VALUES_INCLUDED")
    if col in ("state_bottle_retail", "state_bottle_cost"):
        res.caveats.append("STATE_PRICE_NOT_CONSUMER_PRICE")
    if len(sub) == 0:
        res.caveats.append("EMPTY_IN_COVERAGE")
    elif group_by is not None:
        key = _group_key(sub, group_by)
        rows = [{"key": k, **_stats(g[col])} for k, g in sub.groupby(key, sort=True)]
        res.table = pd.DataFrame(rows)
    return res


# --------------------------------------------------------------------------
# Regression
# --------------------------------------------------------------------------
PRICE_COL, QTY_COL = "state_bottle_retail", "sales_bottles"
MIN_REGRESSION_ROWS = 30


@dataclass
class RegressionResult:
    item_no: Optional[str]
    description: Optional[str]
    filter_info: FilterInfo
    rows_considered: int
    exclusions: Dict[str, int]
    n: int
    distinct_x: int
    distinct_y: int
    slope: float
    intercept: float
    r2_in_sample: float
    by_price: pd.DataFrame
    outliers: pd.DataFrame
    caveats: List[str] = field(default_factory=list)


def fit_price_regression(df: pd.DataFrame, item_no: Optional[str] = None,
                         period: Optional[str] = None,
                         filters: Optional[Mapping[str, Sequence[str]]] = None,
                         coverage: Optional[Coverage] = None,
                         min_rows: int = MIN_REGRESSION_ROWS) -> RegressionResult:
    """OLS of bottles per record on recorded state bottle retail price.

    Uses only finite, positive (price, bottles) pairs. Gates: at least
    ``min_rows`` usable pairs and at least two distinct X and Y values.
    Failing any gate raises GATE_FAILED with every failed gate listed.
    Prices are never derived from dollars / bottles.
    """
    for col in (PRICE_COL, QTY_COL):
        if col not in df:
            raise AnalysisError(INVALID_ARGUMENT, f"Column {col!r} is not in this dataset.")
    filters = dict(filters or {})
    if item_no is not None:
        filters["item_no"] = [str(item_no)]
    sub, finfo = apply_filters(df, period=period, filters=filters, coverage=coverage)

    x, y = sub[PRICE_COL], sub[QTY_COL]
    missing_x = x.isna() | ~np.isfinite(x.fillna(0))
    missing_y = y.isna() | ~np.isfinite(y.fillna(0))
    exclusions = {
        "missing_price": int(missing_x.sum()),
        "missing_quantity": int((missing_y & ~missing_x).sum()),
    }
    remaining = ~missing_x & ~missing_y
    exclusions["nonpositive_price"] = int((remaining & (x <= 0)).sum())
    remaining &= x > 0
    exclusions["nonpositive_quantity"] = int((remaining & (y <= 0)).sum())
    remaining &= y > 0
    pairs = sub[remaining]
    n = len(pairs)
    dx, dy = int(pairs[PRICE_COL].nunique()), int(pairs[QTY_COL].nunique())

    failed = []
    if n < min_rows:
        failed.append(f"INSUFFICIENT_ROWS: {n} usable pairs < {min_rows}")
    if dx < 2:
        failed.append(f"ZERO_VARIANCE_X: {dx} distinct price value(s); a price slope cannot be estimated")
    if dy < 2:
        failed.append(f"ZERO_VARIANCE_Y: {dy} distinct quantity value(s)")
    if failed:
        raise AnalysisError(
            GATE_FAILED, "Regression not estimated: " + "; ".join(failed) + ".",
            hint="Explain why the regression cannot be estimated. Do not derive price from dollars/bottles.",
            details={"rows_considered": len(sub), "usable_pairs": n, "distinct_x": dx,
                     "distinct_y": dy, "exclusions": exclusions, "failed_gates": failed},
            computed={"rows_considered": len(sub), "usable_pairs": n, "distinct_x": dx,
                      "distinct_y": dy, "exclusions": exclusions})

    X = pairs[[PRICE_COL]].to_numpy(dtype=float)
    Y = pairs[QTY_COL].to_numpy(dtype=float)
    model = LinearRegression().fit(X, Y)
    r2 = float(model.score(X, Y))

    resid = Y - model.predict(X)
    sd = resid.std(ddof=1)
    z = resid / sd if sd > 0 else np.zeros_like(resid)
    out_cols = [c for c in ("invoice_id", DATE_COLUMN, "store_no", PRICE_COL, QTY_COL) if c in pairs]
    outliers = pairs.loc[np.abs(z) > 3, out_cols].assign(std_residual=z[np.abs(z) > 3])
    outliers = outliers.reindex(outliers["std_residual"].abs().sort_values(ascending=False).index)

    by_price = (pairs.groupby(PRICE_COL)[QTY_COL]
                .agg(rows="size", mean_bottles="mean", median_bottles="median")
                .reset_index().rename(columns={PRICE_COL: "price"}))

    description = None
    if "im_desc" in pairs and len(pairs):
        description = str(pairs["im_desc"].mode().iloc[0])

    caveats = ["OBSERVATIONAL_NOT_CAUSAL", "PROCUREMENT_NOT_CONSUMER_DEMAND",
               "POOLED_ACROSS_STORES_AND_TIME", "IN_SAMPLE_R2_ONLY"]
    if exclusions["missing_price"]:
        caveats.append("PRICE_MISSINGNESS_EXCLUDED")
    if dx < 5:
        caveats.append("FEW_DISTINCT_PRICES")
    if len(outliers):
        caveats.append("OUTLIERS_PRESENT")

    return RegressionResult(
        item_no=None if item_no is None else str(item_no), description=description,
        filter_info=finfo, rows_considered=len(sub), exclusions=exclusions, n=n,
        distinct_x=dx, distinct_y=dy, slope=float(model.coef_[0]),
        intercept=float(model.intercept_), r2_in_sample=r2,
        by_price=by_price, outliers=outliers, caveats=caveats)


# --------------------------------------------------------------------------
# Data quality profile and value lookup
# --------------------------------------------------------------------------
COMPOSITE_KEY = ("invoice_id", DATE_COLUMN, "store_no", "item_no")
LABEL_PAIRS = (("store_no", "store_name"), ("vendor_number", "vendor_name"),
               ("item_no", "im_desc"), ("category_code", "category_name"))


LONG_INVOICE_ID = r"^INV-\d{11}$"


def invoice_grain(df: pd.DataFrame) -> Dict[str, Any]:
    """What one invoice_id stands for, measured on this data (counts only).

    Answers "can distinct invoice IDs count X?" with observed facts: an
    invoice can hold several product lines, so distinct IDs count invoices
    (store orders), not rows/line items, and nothing here identifies consumers.
    """
    ids = df["invoice_id"].dropna()
    g = df.dropna(subset=["invoice_id"]).groupby("invoice_id")
    lines = g.size()
    out: Dict[str, Any] = {
        "distinct_invoice_ids": int(ids.nunique()),
        "rows": len(df),
        "rows_missing_invoice_id": int(df["invoice_id"].isna().sum()),
        "invoices_with_one_row": int((lines == 1).sum()),
        "invoices_with_several_rows": int((lines > 1).sum()),
        "max_rows_per_invoice": int(lines.max()) if len(lines) else 0,
    }
    if "item_no" in df:
        out["invoices_with_several_distinct_items"] = int((g["item_no"].nunique() > 1).sum())
    for col, name in (("store_no", "stores"), (DATE_COLUMN, "dates")):
        if col in df:
            out[f"invoices_spanning_several_{name}"] = int((g[col].nunique() > 1).sum())
    distinct = pd.Series(ids.unique())
    long_fmt = int(distinct.str.match(LONG_INVOICE_ID).sum())
    out["id_formats_distinct_ids"] = {"INV- plus 11 digits": long_fmt,
                                      "other lengths": int(len(distinct) - long_fmt)}
    return out


def profile_quality(df: pd.DataFrame) -> Dict[str, Any]:
    """Counts only (no rows): missingness, duplicates, signs, label drift."""
    missing = {c: int(df[c].isna().sum()) for c in df.columns}
    prof: Dict[str, Any] = {
        "rows": len(df),
        # Non-zero counts first, so the answer to "what is missing?" is not buried in zeros.
        "columns_with_missing_values": {c: n for c, n in missing.items() if n},
        "missing_value_handling": (
            "Missing values are never imputed. A row missing a group label (e.g. county_name) stays in totals "
            "under 'Unknown', so missing labels do not change overall totals. A row missing the metric being "
            "summed is excluded from that sum and counted as excluded. Prices are never derived."),
        "columns": list(df.columns),
        "missing_by_column": missing,
        "exact_duplicate_rows": int(df.duplicated().sum()),
    }
    if DATE_COLUMN in df and df[DATE_COLUMN].notna().any():
        prof["date_min"] = str(df[DATE_COLUMN].min().date())
        prof["date_max"] = str(df[DATE_COLUMN].max().date())
    if all(c in df for c in COMPOSITE_KEY):
        prof["repeated_composite_key_rows"] = int(df.duplicated(list(COMPOSITE_KEY)).sum())
    if "invoice_id" in df:
        prof["distinct_invoice_ids"] = int(df["invoice_id"].nunique())
        prof["rows_with_previously_seen_invoice_id"] = int(df["invoice_id"].duplicated().sum())
        prof["invoice_grain"] = invoice_grain(df)
    signs = {}
    for c in ("sales_dollars", "sales_bottles", "sales_liters", "state_bottle_cost", "state_bottle_retail"):
        if c in df:
            signs[c] = {"negative": int((df[c] < 0).sum()), "zero": int((df[c] == 0).sum())}
    prof["sign_counts"] = signs
    if "sales_liters" in df and "sales_bottles" in df:
        prof["zero_liters_nonzero_bottles"] = int(((df["sales_liters"] == 0) & (df["sales_bottles"] != 0)).sum())
    drift = {}
    for key, label in LABEL_PAIRS:
        if key in df and label in df:
            n_labels = df.groupby(key)[label].nunique()
            drift[f"{key}->{label}"] = int((n_labels > 1).sum())
    prof["keys_with_multiple_labels"] = drift
    prof["distinct_counts"] = {c: int(df[c].nunique()) for c in
                               ("store_no", "county_name", "category_name", "vendor_number", "item_no")
                               if c in df}
    return prof


def lookup_values(df: pd.DataFrame, column: str, query: str, limit: int = 20) -> Dict[str, Any]:
    """Case-insensitive substring search returning matching keys with row counts."""
    if column not in LOOKUP_COLUMNS:
        raise AnalysisError(INVALID_ARGUMENT, f"Cannot look up {column!r}.",
                            hint=f"Searchable columns: {sorted(LOOKUP_COLUMNS)}.")
    if column not in df:
        raise AnalysisError(INVALID_ARGUMENT, f"Column {column!r} is not in this dataset.")
    if not isinstance(query, str) or not query.strip():
        raise AnalysisError(INVALID_ARGUMENT, "Query must be a non-empty string.")
    limit = max(1, min(int(limit), 50))
    key = LOOKUP_COLUMNS[column]
    hit = df[df[column].fillna("").str.contains(query.strip(), case=False, regex=False)]
    cols = [key] if key == column else [key, column]
    matches = hit.groupby(cols).size().reset_index(name="rows").sort_values(
        ["rows"] + cols, ascending=[False] + [True] * len(cols))
    return {"column": column, "query": query, "total_matches": len(matches),
            "truncated": len(matches) > limit,
            "matches": matches.head(limit).to_dict(orient="records")}
