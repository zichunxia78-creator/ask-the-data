"""Stage 2: the tool layer between the LLM and the analytics functions.

Responsibilities (all Python, none delegated to the model):
* publish strict JSON schemas for OpenAI native tool calling
* parse + validate tool arguments; never let an exception escape
* turn every failure into {"ok": false, "error_code", "message", "hint"}
* keep full results in a ResultStore; send the model only a compact,
  truncated observation with a result_id
* attach dataset-level and result-level caveats with plain-English text
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd

from agent import analytics as an
from agent.analytics import AnalysisError
from agent.data import Dataset, load_dictionary, load_view
from agent.provenance import BREAKDOWN, is_stated, stated_periods

MAX_TABLE_ROWS = 25

# Error codes added at this layer (the analytics layer defines the rest).
MALFORMED_ARGS = "MALFORMED_ARGS"
UNKNOWN_TOOL = "UNKNOWN_TOOL"
TOOL_FAILURE = "TOOL_FAILURE"
UNSUPPORTED_REQUEST = "UNSUPPORTED_REQUEST"  # set by the loop (agent/scope.py)
DUPLICATE_CALL = "DUPLICATE_CALL"            # set by the loop (no-progress guard)
GROUNDING_FAILED = "GROUNDING_FAILED"

TERMINAL_TOOLS = ("ask_clarification", "final_answer")
ANALYSIS_TOOLS = ("aggregate_metric", "compare_periods", "describe_metric", "fit_price_regression")

CAVEAT_TEXT = {
    "SCOPE_20_STORES": "Covers only the 20 included stores in calendar 2025; these are not statewide totals.",
    "PROCUREMENT_NOT_CONSUMER_SALES": "Amounts are state sales to licensed retailers (procurement), not consumer sales, retail revenue or profit.",
    "DUP_POLICY_PREPARED": "Prepared view: exact duplicate rows were removed as a teaching assumption; 4 repeated invoice/date/store/item combinations remain unexplained.",
    "RAW_INCLUDES_DUPLICATES": "Raw view: includes 4,802 exact repeated rows, so totals are higher than in the prepared view.",
    "SYNTHETIC_FIXTURE": "Synthetic test data, not real business records.",
    "INVOICE_NOT_TRANSACTION": ("One invoice_id is one store's order on one date and can hold several product rows. "
                                "Distinct invoice IDs therefore count invoices (store orders) only; they are not row, "
                                "line-item or consumer-transaction counts, and the data has no customer identifier. "
                                "invoice_id is not a unique row key, and its format varies, so do not parse it."),
    "MISSING_METRIC_EXCLUDED": "Rows missing the metric were excluded and counted, not imputed.",
    "NEGATIVE_VALUES_INCLUDED": "Negative rows are kept in signed totals; their cause (e.g. returns) is not verified.",
    "UNKNOWN_GROUP_PRESENT": "Rows with a missing group label are shown as 'Unknown' so totals reconcile.",
    "MULTIPLE_LABELS_PER_KEY": "Some identifiers have several recorded names; results are grouped by identifier.",
    "EMPTY_IN_COVERAGE": "No matching records inside the covered period; this is not proof of zero real-world activity.",
    "PARTIAL_PERIOD_COVERAGE": "The requested period extends beyond the data; only the covered part is included.",
    "PERIODS_WITHOUT_RECORDS": "Some periods in the range have no records; changes are versus the previous period present.",
    "ZERO_VOLUME_ROWS": "Some rows record zero liters despite nonzero bottles.",
    "TIE_AT_TOP_N_BOUNDARY": "A tie exists at the top-N cut-off; the ranking boundary is arbitrary.",
    "DECOMPOSITION_NOT_CAUSAL": "Contribution to change is arithmetic decomposition, not a cause.",
    "OBSERVATIONAL_NOT_CAUSAL": "Observational association only; it does not show that price changes cause quantity changes.",
    "PROCUREMENT_NOT_CONSUMER_DEMAND": "Bottles ordered by retailers are not consumer demand.",
    "POOLED_ACROSS_STORES_AND_TIME": "Pools different stores and dates; store size, bulk buying and seasonality are not controlled.",
    "IN_SAMPLE_R2_ONLY": "R² is in-sample only; the model was not validated for prediction.",
    "PRICE_MISSINGNESS_EXCLUDED": "Rows without a recorded price were excluded; price is never derived from dollars/bottles.",
    "FEW_DISTINCT_PRICES": "Very few distinct prices; the slope is effectively a comparison of a few price points.",
    "OUTLIERS_PRESENT": "Some records have standardized residuals beyond ±3.",
    "STATE_PRICE_NOT_CONSUMER_PRICE": "State bottle prices are not consumer checkout prices and do not measure retailer profit.",
}

KNOWN_ISSUES = [
    "invoice_id repeats across different products; unique invoice IDs are not transactions or customers.",
    "Raw subset has 4,802 exact repeated rows; the prepared view removes only those.",
    "4 repeated (invoice_id, ordered_on, store_no, item_no) combinations remain in the prepared view; cause unresolved.",
    "state_bottle_cost and state_bottle_retail are blank in 11,306 rows; prices are never imputed.",
    "Some rows have negative dollars/bottles; kept in signed totals, cause not verified.",
    "863 rows record zero liters despite nonzero bottles.",
    "3 stores have more than one recorded store_name; group by store_no.",
    "The source export (3,007,599 rows) disagrees with the catalog count (2,490,620); unresolved.",
]
NOT_IN_DATA = [
    "consumer checkout sales or consumer demand",
    "retail selling prices, retailer revenue or profit",
    "sales targets or budgets",
    "inventory levels or stockouts",
    "promotions",
    "any period outside calendar 2025",
    "statewide totals (only 20 deterministically selected stores)",
]


# --------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------
@dataclass
class StoredResult:
    result_id: str
    tool: str
    args: dict
    result: Any
    observation: dict


class ResultStore:
    """Full results stay here, in Python. The model only sees observations."""

    def __init__(self) -> None:
        self._items: Dict[str, StoredResult] = {}

    def add(self, tool: str, args: dict, result: Any, observation: dict) -> str:
        rid = f"R{len(self._items) + 1}"
        self._items[rid] = StoredResult(rid, tool, args, result, observation)
        return rid

    def get(self, rid: str) -> StoredResult:
        return self._items[rid]

    def __contains__(self, rid: object) -> bool:
        return rid in self._items

    def __iter__(self):
        return iter(self._items.values())

    def summary_line(self, rid: str) -> str:
        r = self._items[rid]
        shown = {k: v for k, v in r.args.items() if v not in (None, [], {})}
        return f"{rid}: {r.tool}({json.dumps(shown, sort_keys=True)})"


@dataclass
class ToolOutput:
    observation: dict
    result: Any = None


# --------------------------------------------------------------------------
# Context
# --------------------------------------------------------------------------
class ToolContext:
    def __init__(self, dataset: Dataset, raw_loader: Callable[[], Dataset] = lambda: load_view("raw")):
        self.ds = dataset
        self._raw_loader = raw_loader
        self._raw: Optional[Dataset] = None
        self.results = ResultStore()
        self.dictionary = load_dictionary().set_index("column")
        # Set by the loop each turn. `context` is the analysis setup CONFIRMED by an
        # earlier verified answer (not merely an earlier successful call), so
        # metric_source/period_source='context' can be checked against real values.
        self.context: Dict[str, Any] = {}
        self.user_texts: List[str] = []  # every user message so far (set by the loop)
        self.today = None                # date for "last year"; None = today (tests pin it)

    @property
    def coverage_years(self) -> List[int]:
        cov = self.ds.coverage
        if cov:
            return list(range(cov[0].year, cov[1].year + 1))
        if "ordered_on" in self.ds.df and self.ds.df["ordered_on"].notna().any():
            d = self.ds.df["ordered_on"]
            return list(range(d.min().year, d.max().year + 1))
        return []

    @property
    def raw(self) -> Dataset:
        if self.ds.view == "raw":
            return self.ds
        if self._raw is None:
            self._raw = self._raw_loader()
        return self._raw

    @property
    def is_real(self) -> bool:
        return self.ds.view in ("prepared", "raw")

    def dataset_caveats(self, ds: Optional[Dataset] = None) -> List[str]:
        view = (ds or self.ds).view
        if view == "prepared":
            return ["SCOPE_20_STORES", "PROCUREMENT_NOT_CONSUMER_SALES", "DUP_POLICY_PREPARED"]
        if view == "raw":
            return ["SCOPE_20_STORES", "PROCUREMENT_NOT_CONSUMER_SALES", "RAW_INCLUDES_DUPLICATES"]
        return ["SYNTHETIC_FIXTURE"]

    def caveats(self, codes: List[str], ds: Optional[Dataset] = None) -> List[dict]:
        seen, out = set(), []
        for c in self.dataset_caveats(ds) + list(codes):
            if c not in seen:
                seen.add(c)
                out.append({"code": c, "text": CAVEAT_TEXT.get(c, c)})
        return out


# --------------------------------------------------------------------------
# JSON helpers: compact, JSON-safe numbers
# --------------------------------------------------------------------------
def num(x: Any) -> Any:
    if x is None or isinstance(x, (bool, str)):
        return x
    if isinstance(x, pd.Timestamp):
        return str(x.date())
    try:
        f = float(x)
    except (TypeError, ValueError):
        return str(x)
    if math.isnan(f) or math.isinf(f):
        return None
    if f.is_integer() and abs(f) < 1e15:
        return int(f)
    if abs(f) >= 100:
        return round(f, 2)
    if abs(f) >= 1:
        return round(f, 4)
    return float(f"{f:.6g}")


def records(df: Optional[pd.DataFrame], limit: int = MAX_TABLE_ROWS) -> List[dict]:
    if df is None:
        return []
    return [{k: (v if isinstance(v, str) else num(v)) for k, v in rec.items()}
            for rec in df.head(limit).to_dict(orient="records")]


def _table_fields(df: Optional[pd.DataFrame], limit: int) -> dict:
    n = 0 if df is None else len(df)
    return {"table": records(df, limit), "table_rows_total": n, "table_truncated": n > limit}


def _clean_filters(filters: Optional[dict]) -> Optional[dict]:
    cleaned = {k: v for k, v in (filters or {}).items() if v}
    return cleaned or None


def _require(value: Any, what: str, hint: str) -> None:
    if value is None:
        raise AnalysisError(an.NEEDS_CLARIFICATION, f"No {what} specified.", hint=hint)


SOURCES = ("user", "context", "assumed")


# Words that show the USER named a measure. Deliberately narrow: "sales",
# "performance" or "best" do not name one. Unusual phrasing => an extra
# clarifying question, the safer way to fail.
METRIC_WORDS = {
    "dollars": r"dollar|\$|usd|procure|purchas|spend|spent|amount|\bcost|\bbuy|\bbought",
    "bottles": r"bottle",
    "liters": r"lit(er|re)|volume",
}


def _span(period: str) -> Tuple[pd.Timestamp, pd.Timestamp]:
    p = an.parse_period(period)          # raises AnalysisError (e.g. fiscal) -> returned to the model
    return p.start, p.end


def _check_sources(ctx: "ToolContext", metric: Optional[str] = None, periods: Optional[List[str]] = None,
                   **sources: Optional[str]) -> None:
    """The model must say where each key choice came from, and Python checks the claim:
      'assumed'  -> refused: ask the user instead;
      'context'  -> the value must equal what the confirmed context holds;
      'user'     -> metric: the user's words must name that measure;
                    period: must be a period the user actually stated (agent/provenance.py).
    """
    for field_name, src in sources.items():
        what = field_name.replace("_source", "")
        if src == "assumed":
            raise AnalysisError(
                an.NEEDS_CLARIFICATION, f"The {what} was assumed, not stated by the user.",
                hint=f"Call ask_clarification to ask the user which {what} they mean.")
    said = " ".join(ctx.user_texts).lower()
    m_src = sources.get("metric_source")
    if m_src == "context" and metric is not None and ctx.context.get("metric") != metric:
        held = ctx.context.get("metric")
        raise AnalysisError(
            an.NEEDS_CLARIFICATION,
            f"metric_source='context' but the confirmed context " +
            (f"holds metric {held!r}, not {metric!r}." if held else "has no confirmed metric."),
            hint="Use the confirmed metric, or 'user' if the user's words name the new one; otherwise ask.",
            details={"confirmed_context": ctx.context or None})
    if m_src == "user" and metric in METRIC_WORDS and not re.search(METRIC_WORDS[metric], said):
        raise AnalysisError(
            an.NEEDS_CLARIFICATION,
            f"metric_source='user' but the user's messages do not name a measure matching {metric!r}.",
            hint="Call ask_clarification: ask whether they mean procurement dollars, bottles or liters.")

    p_src = sources.get("period_source")
    periods = [p for p in (periods or []) if p]
    if not periods or p_src not in ("user", "context"):
        return
    stated = stated_periods(ctx.user_texts, ctx.coverage_years, ctx.today)
    held = [ctx.context[k] for k in ("period", "period_a", "period_b") if ctx.context.get(k)]
    held_spans = [_span(h) for h in held]
    breakdown = bool(BREAKDOWN.search(said))
    label = lambda sp: f"{sp[0].date()}..{sp[1].date()}"
    for period in periods:
        span = _span(period)
        ok_user = is_stated(span, stated, breakdown)
        ok_ctx = is_stated(span, held_spans, breakdown)
        # one period_source covers both periods of a comparison: each must be confirmed by either
        ok = (ok_user or ok_ctx) if len(periods) > 1 else (ok_user if p_src == "user" else ok_ctx)
        if not ok:
            raise AnalysisError(
                an.NEEDS_CLARIFICATION,
                f"period_source={p_src!r} but {period!r} ({label(span)}) is not "
                + ("a period the user stated." if p_src == "user" or len(periods) > 1
                   else "the period in the confirmed context."),
                hint="Use exactly the period the user stated (or the confirmed one); if the user named none, "
                     "or used a vague or relative period (e.g. 'summer', 'last quarter'), ask which dates they mean.",
                details={"user_stated_periods": [label(sp) for sp in stated] or None,
                         "confirmed_context_periods": held or None})


METRIC_HINT = ("Ask the user which measure they mean: procurement dollars, bottles or liters. "
               "Do not choose one for them.")
PERIOD_HINT = "Ask the user which calendar period they mean (the data covers calendar 2025)."


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------
def describe_dataset(ctx: ToolContext) -> ToolOutput:
    df = ctx.ds.df
    cols = []
    for c in df.columns:
        if c in ctx.dictionary.index:
            row = ctx.dictionary.loc[c]
            cols.append({"name": c, "meaning": row["project_interpretation"],
                         "unit": row["unit_or_format"], "caveat": row["caveat"]})
        else:
            cols.append({"name": c})
    cov = ctx.ds.coverage
    obs = {
        "view": ctx.ds.view, "description": ctx.ds.description, "rows": len(df),
        "coverage": {"start": str(cov[0].date()), "end": str(cov[1].date())} if cov else None,
        "grain": "one row per invoice line (product on an invoice); not one row per transaction or customer",
        "columns": cols,
        "metrics": an.METRICS, "describe_metrics": an.DESCRIBE_METRICS,
        "group_by_options": sorted(an.CATEGORICAL_GROUPS) + list(an.TIME_GROUPS),
        "known_issues": KNOWN_ISSUES if ctx.is_real else [],
        "not_in_data": NOT_IN_DATA if ctx.is_real else [],
        "caveats": ctx.caveats([]),
    }
    return ToolOutput(obs)


def profile_quality(ctx: ToolContext, view: str = "active") -> ToolOutput:
    ds = ctx.raw if view == "raw" else ctx.ds
    prof = an.profile_quality(ds.df)
    prof.pop("columns", None)
    codes = ["INVOICE_NOT_TRANSACTION"] if "invoice_grain" in prof else []
    obs = {"view": ds.view, **prof, "caveats": ctx.caveats(codes, ds)}
    return ToolOutput(obs, result=prof)


def check_coverage(ctx: ToolContext, period: str) -> ToolOutput:
    p = an.parse_period(period)
    cov = ctx.ds.coverage or an._coverage_of(ctx.ds.df, None)
    if cov is None:
        raise AnalysisError(an.INVALID_ARGUMENT, "This dataset has no order dates.")
    info = an.check_coverage(p, cov)
    return ToolOutput(info, result=info)


def lookup_values(ctx: ToolContext, column: str, query: str, limit: Optional[int] = None) -> ToolOutput:
    out = an.lookup_values(ctx.ds.df, column, query, limit or 10)
    out["matches"] = [{k: num(v) if not isinstance(v, str) else v for k, v in m.items()} for m in out["matches"]]
    return ToolOutput(out, result=out)


def aggregate_metric(ctx: ToolContext, metric: Optional[str], period: Optional[str],
                     metric_source: str, period_source: str,
                     group_by: Optional[str] = None, filters: Optional[dict] = None,
                     top_n: Optional[int] = None) -> ToolOutput:
    _check_sources(ctx, metric, [period], metric_source=metric_source, period_source=period_source)
    _require(metric, "metric", METRIC_HINT)
    if "ordered_on" in ctx.ds.df:
        _require(period, "period", PERIOD_HINT)
    r = an.aggregate(ctx.ds.df, metric, group_by, period, _clean_filters(filters), top_n,
                     coverage=ctx.ds.coverage)
    obs = {
        "metric": f"{metric} ({r.metric_column}, signed sum)", "group_by": group_by,
        "period": r.filter_info.period, "filters": r.filter_info.filters or None,
        "coverage": r.filter_info.coverage,
        "rows_matched": r.rows_matched, "rows_used": r.rows_used,
        "rows_excluded_missing_metric": r.rows_excluded_missing_metric,
        "negative_rows": r.negative_rows, "total": num(r.total),
        **({"top_n": top_n, "top_n_total": num(r.top_n_total),
            "top_n_share_pct": num(r.top_n_share_pct)} if top_n else {}),
        **_table_fields(r.table, top_n or MAX_TABLE_ROWS),
        "caveats": ctx.caveats(r.caveats), "notes": r.notes,
    }
    return ToolOutput(obs, result=r)


def compare_periods(ctx: ToolContext, metric: Optional[str], period_a: str, period_b: str,
                    metric_source: str, period_source: str,
                    group_by: Optional[str] = None, filters: Optional[dict] = None,
                    top_n: Optional[int] = None) -> ToolOutput:
    _check_sources(ctx, metric, [period_a, period_b], metric_source=metric_source, period_source=period_source)
    _require(metric, "metric", METRIC_HINT)
    r = an.compare_periods(ctx.ds.df, metric, period_a, period_b, group_by,
                           _clean_filters(filters), coverage=ctx.ds.coverage)
    obs = {
        "metric": f"{metric} ({r.period_a.metric_column}, signed sum)", "group_by": group_by,
        "period_a": r.period_a.filter_info.period, "total_a": num(r.period_a.total),
        "period_b": r.period_b.filter_info.period, "total_b": num(r.period_b.total),
        "change_abs": num(r.change_abs), "change_pct": num(r.change_pct),
        "rows_used_a": r.period_a.rows_used, "rows_used_b": r.period_b.rows_used,
        **_table_fields(r.table, top_n or MAX_TABLE_ROWS),
        "caveats": ctx.caveats(r.caveats),
    }
    return ToolOutput(obs, result=r)


def describe_metric(ctx: ToolContext, metric: Optional[str], period: Optional[str],
                    metric_source: str, period_source: str,
                    group_by: Optional[str] = None, filters: Optional[dict] = None) -> ToolOutput:
    _check_sources(ctx, metric, [period], metric_source=metric_source, period_source=period_source)
    _require(metric, "metric", METRIC_HINT)
    if "ordered_on" in ctx.ds.df:
        _require(period, "period", PERIOD_HINT)
    r = an.describe_metric(ctx.ds.df, metric, group_by, period, _clean_filters(filters),
                           coverage=ctx.ds.coverage)
    obs = {"metric": f"{metric} ({r.metric_column}, per record)", "group_by": group_by,
           "period": r.filter_info.period, "filters": r.filter_info.filters or None,
           "overall": {k: num(v) for k, v in r.overall.items()},
           **_table_fields(r.table, MAX_TABLE_ROWS), "caveats": ctx.caveats(r.caveats)}
    return ToolOutput(obs, result=r)


def fit_price_regression(ctx: ToolContext, item_no: Optional[str], period: Optional[str] = None,
                         filters: Optional[dict] = None) -> ToolOutput:
    if "item_no" in ctx.ds.df:
        _require(item_no, "item_no", "Ask which product (item_no) to analyse; use lookup_values to find it.")
    r = an.fit_price_regression(ctx.ds.df, item_no, period, _clean_filters(filters),
                                coverage=ctx.ds.coverage)
    obs = {
        "model": "OLS: sales_bottles per record ~ state_bottle_retail (recorded state price to retailer)",
        "item_no": r.item_no, "description": r.description, "period": r.filter_info.period,
        "rows_considered": r.rows_considered, "exclusions": r.exclusions, "n": r.n,
        "distinct_prices": r.distinct_x, "distinct_quantities": r.distinct_y,
        "slope": num(r.slope), "intercept": num(r.intercept), "r2_in_sample": num(r.r2_in_sample),
        "by_price": records(r.by_price), "outlier_count": len(r.outliers),
        "outliers_top5": records(r.outliers, 5),
        "caveats": ctx.caveats(r.caveats),
    }
    return ToolOutput(obs, result=r)


# --------------------------------------------------------------------------
# Schemas (OpenAI strict function calling: every field required, nullable
# fields use ["type", "null"], no additional properties)
# --------------------------------------------------------------------------
def _nullable(schema: dict) -> dict:
    s = dict(schema)
    s["type"] = [s["type"], "null"]
    if "enum" in s:
        s["enum"] = list(s["enum"]) + [None]
    return s


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


STR = {"type": "string"}
INT = {"type": "integer"}
PERIOD_DESC = "Calendar period: '2025', '2025-Q2', '2025-05' or '2025-04-01/2025-06-30'."
FILTERS = _nullable(_obj({c: _nullable({"type": "array", "items": STR}) for c in an.FILTERABLE_COLUMNS}))
FILTERS["description"] = "Exact text identifiers to keep (e.g. store_no ['010386']). null = no filter."
CAT_GROUP = {"type": "string", "enum": sorted(an.CATEGORICAL_GROUPS)}
ALL_GROUP = {"type": "string", "enum": sorted(an.CATEGORICAL_GROUPS) + list(an.TIME_GROUPS)}
METRIC = {"type": "string", "enum": sorted(an.METRICS)}
SOURCE_DESC = ("Where this choice came from: 'user' = the user's words state it; 'context' = taken from the "
               "confirmed analysis context of an earlier turn; 'assumed' = you chose it. 'assumed' makes the "
               "tool return NEEDS_CLARIFICATION, so ask instead of assuming.")
# v7: the v6 sentence "Python checks the claim: ..." was removed from this description. Live runs
# showed the model then "verifying" with extra tool calls after a correct first call (wandering to
# the step limit). The checks still run in _check_sources; the model learns of them only when a
# claim fails, through the error message and hint.
SRC = {"type": "string", "enum": list(SOURCES), "description": SOURCE_DESC}


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    handler: Optional[Callable[..., ToolOutput]] = None

    def schema(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": self.parameters, "strict": True}}


def build_tools() -> List[Tool]:
    return [
        Tool("describe_dataset",
             "Schema, column meanings, coverage, grain, known issues and which kinds of data are NOT in this dataset "
             "(e.g. targets, inventory). For missing VALUES in the data, use profile_quality. No rows.",
             _obj({}), describe_dataset),
        Tool("profile_quality",
             "Observed data quality: missing-value counts per column, exact duplicates, repeated invoice/item keys, "
             "distinct invoice_ids vs rows (invoice_id is not a transaction ID), negative/zero values, label drift. "
             "Use for any question about what is missing, duplicated or how rows/invoices are counted. "
             "Its result says how missing values affect totals, so no extra aggregate calls are needed for that. "
             "view='raw' inspects the original file with duplicates.",
             _obj({"view": {"type": "string", "enum": ["active", "raw"]}}), profile_quality),
        Tool("check_coverage", "Is a calendar period covered, partial or unavailable in this data?",
             _obj({"period": {**STR, "description": PERIOD_DESC}}), check_coverage),
        Tool("lookup_values",
             "Find exact identifiers by text search, e.g. column='im_desc', query='fireball' to get item_no.",
             _obj({"column": {"type": "string", "enum": sorted(an.LOOKUP_COLUMNS)}, "query": STR,
                   "limit": _nullable(INT)}), lookup_values),
        Tool("aggregate_metric",
             "Signed total of a metric, optionally grouped and ranked. metric/period null = user did not say "
             "(the tool will ask for clarification). Example: metric='dollars', group_by='store', period='2025-Q1', top_n=5. "
             "For a series over time use ONE call per metric: period='2025', group_by='quarter' (or 'month'); "
             "the result includes period-over-period changes.",
             _obj({"metric": _nullable(METRIC), "metric_source": SRC,
                   "period": {**_nullable(STR), "description": PERIOD_DESC}, "period_source": SRC,
                   "group_by": _nullable(ALL_GROUP), "filters": FILTERS, "top_n": _nullable(INT)}),
             aggregate_metric),
        Tool("compare_periods",
             "Change in a metric from period_a (baseline) to period_b, optionally by group. Both periods must be in coverage.",
             _obj({"metric": _nullable(METRIC), "metric_source": SRC, "period_a": STR, "period_b": STR,
                   "period_source": SRC, "group_by": _nullable(CAT_GROUP), "filters": FILTERS,
                   "top_n": _nullable(INT)}),
             compare_periods),
        Tool("describe_metric",
             "Per-record descriptive statistics (count, missing, mean, median, std, min, max) of a metric or recorded price.",
             _obj({"metric": _nullable({"type": "string", "enum": sorted(an.DESCRIBE_METRICS)}),
                   "metric_source": SRC,
                   "period": {**_nullable(STR), "description": PERIOD_DESC}, "period_source": SRC,
                   "group_by": _nullable(ALL_GROUP), "filters": FILTERS}),
             describe_metric),
        Tool("fit_price_regression",
             "For ONE item, regress bottles per record on recorded state bottle retail price. Python applies exclusions and gates "
             "and reports if the regression cannot be estimated, so call it rather than judging feasibility yourself. "
             "Price is the recorded state_bottle_retail only, never dollars/bottles. item_no may be null only for a "
             "dataset without item_no (e.g. a synthetic fixture).",
             _obj({"item_no": _nullable(STR), "period": {**_nullable(STR), "description": PERIOD_DESC},
                   "filters": FILTERS}),
             fit_price_regression),
        Tool("ask_clarification",
             "Ask the user a clarifying question and end this turn. Use when metric, period, or meaning is ambiguous.",
             _obj({"question": STR, "options": _nullable({"type": "array", "items": STR})})),
        Tool("final_answer",
             "Give the final answer and end this turn. Quote only numbers that appear in tool results; cite their result_ids.",
             _obj({"answer": STR, "cited_result_ids": {"type": "array", "items": STR},
                   "assumptions": {"type": "array", "items": STR},
                   "limitations": {"type": "array", "items": STR}})),
    ]


# --------------------------------------------------------------------------
# Validation (a small subset of JSON Schema, enough for the schemas above)
# --------------------------------------------------------------------------
def _is(value: Any, t: str) -> bool:
    return {
        "string": lambda v: isinstance(v, str),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
        "array": lambda v: isinstance(v, list),
        "object": lambda v: isinstance(v, dict),
        "null": lambda v: v is None,
    }[t](value)


def _accepts_null(schema: dict) -> bool:
    t = schema.get("type")
    return t == "null" or (isinstance(t, list) and "null" in t)


def validate(schema: dict, value: Any, path: str = "arguments") -> Optional[str]:
    t = schema.get("type")
    types = t if isinstance(t, list) else ([t] if t else [])
    if types and not any(_is(value, x) for x in types):
        return f"{path}: expected {' or '.join(types)}, got {type(value).__name__}"
    if value is None:
        return None
    if "enum" in schema and value not in schema["enum"]:
        return f"{path}: {value!r} is not one of {[e for e in schema['enum'] if e is not None]}"
    if isinstance(value, dict) and "properties" in schema:
        props = schema["properties"]
        extra = sorted(set(value) - set(props))
        if extra and schema.get("additionalProperties") is False:
            return f"{path}: unexpected field(s) {extra}"
        for k in schema.get("required", []):
            if k not in value:
                return f"{path}: missing required field {k!r}"
        for k, v in value.items():
            err = validate(props[k], v, f"{path}.{k}")
            if err:
                return err
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            err = validate(schema["items"], v, f"{path}[{i}]")
            if err:
                return err
    return None


def _fill_missing_nullable(schema: dict, args: dict) -> dict:
    """Lenient for small models: an omitted nullable field means null."""
    out = dict(args)
    for k, s in schema.get("properties", {}).items():
        if k not in out and _accepts_null(s):
            out[k] = None
        elif isinstance(out.get(k), dict) and "properties" in s:
            out[k] = _fill_missing_nullable(s, out[k])  # e.g. filters={"store_no": [...]}
    return out


def error(code: str, message: str, hint: str = "", details: Optional[dict] = None) -> dict:
    return {"ok": False, "error_code": code, "message": message, "hint": hint, "details": details or {}}


# --------------------------------------------------------------------------
# Registry / dispatcher
# --------------------------------------------------------------------------
class ToolRegistry:
    """Dispatches tool calls. ``overrides`` replaces handlers by name and exists
    for evaluator fault injection only; production code never passes it."""

    def __init__(self, ctx: ToolContext, overrides: Optional[Dict[str, Callable[..., Any]]] = None):
        self.ctx = ctx
        self.tools: Dict[str, Tool] = {t.name: t for t in build_tools()}
        self.overrides = dict(overrides or {})

    def schemas(self) -> List[dict]:
        return [t.schema() for t in self.tools.values()]

    def parse(self, name: str, arguments: Optional[str]) -> Tuple[Optional[dict], Optional[dict]]:
        """Return (args, None) or (None, error_observation)."""
        if name not in self.tools:
            return None, error(UNKNOWN_TOOL, f"There is no tool named {name!r}.",
                               hint=f"Available tools: {sorted(self.tools)}.")
        try:
            args = json.loads(arguments or "{}")
        except json.JSONDecodeError as exc:
            return None, error(MALFORMED_ARGS, f"Arguments are not valid JSON: {exc.msg}.",
                               hint="Send a JSON object matching the tool schema.")
        if not isinstance(args, dict):
            return None, error(MALFORMED_ARGS, "Arguments must be a JSON object.")
        schema = self.tools[name].parameters
        args = _fill_missing_nullable(schema, args)
        problem = validate(schema, args)
        if problem:
            return None, error(an.INVALID_ARGUMENT, problem, hint="Fix the argument and retry once.")
        return args, None

    def dispatch(self, name: str, arguments: Optional[str]) -> Tuple[dict, Optional[dict]]:
        """Run a non-terminal tool. Returns (observation, parsed_args_or_None)."""
        args, err = self.parse(name, arguments)
        if err:
            return err, None
        handler = self.overrides.get(name) or self.tools[name].handler
        try:
            out = handler(self.ctx, **args)
        except AnalysisError as exc:
            return exc.to_dict(), args
        except Exception as exc:  # noqa: BLE001 - every failure must become data
            return error(TOOL_FAILURE, f"{type(exc).__name__}: {exc}",
                         hint="Internal tool error. Do not invent results."), args
        if not isinstance(out, ToolOutput):
            # e.g. an injected {"ok": false, "error": "SIMULATED_TOOL_FAILURE"}
            if isinstance(out, dict) and out.get("ok") is False:
                code = out.get("error_code") or TOOL_FAILURE
                return error(code, str(out.get("message") or out.get("error") or "tool failed"),
                             hint="Tool failure. Do not invent results."), args
            return error(TOOL_FAILURE, "Tool returned an unexpected value."), args
        rid = self.ctx.results.add(name, args, out.result, out.observation)
        return {"ok": True, "result_id": rid, **out.observation}, args
