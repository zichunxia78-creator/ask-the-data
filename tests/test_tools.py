"""Stage 2: tool layer - schemas, validation, structured errors, result store."""
import json

import pytest

from agent import tools as T
from agent.analytics import NEEDS_CLARIFICATION, NOT_FOUND, UNAVAILABLE_PERIOD


@pytest.fixture
def reg(prepared):
    r = T.ToolRegistry(T.ToolContext(prepared))
    # a user who named the measures AND the periods these tests use (period claims are checked too)
    r.ctx.user_texts = ["procurement dollars, bottles and liters for 2025 and 2025-Q1, plus 2024-Q2"]
    return r


def run(reg, name, **args):
    if name in ("aggregate_metric", "compare_periods", "describe_metric"):
        args.setdefault("metric_source", "user")
        args.setdefault("period_source", "user")
    obs, _ = reg.dispatch(name, json.dumps(args))
    return obs


def test_schemas_are_strict_and_complete(reg):
    for s in reg.schemas():
        fn = s["function"]
        assert fn["strict"] is True
        p = fn["parameters"]
        assert p["additionalProperties"] is False and set(p["required"]) == set(p["properties"])


def test_aggregate_observation_is_compact_and_cited(reg):
    obs = run(reg, "aggregate_metric", metric="dollars", period="2025", group_by="item")
    assert obs["ok"] and obs["result_id"] == "R1"
    assert len(obs["table"]) == T.MAX_TABLE_ROWS and obs["table_truncated"] and obs["table_rows_total"] > 1000
    codes = [c["code"] for c in obs["caveats"]]
    assert codes[:3] == ["SCOPE_20_STORES", "PROCUREMENT_NOT_CONSUMER_SALES", "DUP_POLICY_PREPARED"]
    assert len(json.dumps(obs)) < 8000
    full = reg.ctx.results.get("R1").result
    assert len(full.table) == obs["table_rows_total"]      # full result kept in Python only


@pytest.mark.parametrize("args,missing", [
    ({"metric": None, "period": "2025"}, "metric"),
    ({"metric": "dollars", "period": None}, "period"),
])
def test_missing_metric_or_period_forces_clarification(reg, args, missing):
    obs = run(reg, "aggregate_metric", **args)
    assert obs["error_code"] == NEEDS_CLARIFICATION and missing in obs["message"]


def test_regression_requires_item_on_real_data(reg):
    assert run(reg, "fit_price_regression", item_no=None)["error_code"] == NEEDS_CLARIFICATION


def test_omitted_nullable_fields_default_to_null(reg):
    obs = run(reg, "aggregate_metric", metric="bottles", period="2025-Q1")
    assert obs["ok"] and obs["group_by"] is None


@pytest.mark.parametrize("name,arguments,code", [
    ("drop_table", "{}", T.UNKNOWN_TOOL),
    ("aggregate_metric", "{metric: dollars", T.MALFORMED_ARGS),
    ("aggregate_metric", "[1, 2]", T.MALFORMED_ARGS),
    ("aggregate_metric", json.dumps({"metric_source": "user", "period_source": "user", "metric": "profit", "period": "2025"}), "INVALID_ARGUMENT"),
    ("aggregate_metric", json.dumps({"metric_source": "user", "period_source": "user", "metric": "dollars", "period": "2025", "sql": "x"}), "INVALID_ARGUMENT"),
    ("aggregate_metric", json.dumps({"metric_source": "user", "period_source": "user", "metric": "dollars", "period": "2025", "top_n": "5"}), "INVALID_ARGUMENT"),
    ("aggregate_metric", json.dumps({"metric_source": "user", "period_source": "user", "metric": "dollars", "period": "2024-Q2"}), UNAVAILABLE_PERIOD),
    ("aggregate_metric", json.dumps({"metric_source": "user", "period_source": "user", "metric": "dollars", "period": "2025",
                                     "filters": {"store_no": ["10386"]}}), NOT_FOUND),
])
def test_every_failure_is_structured(reg, name, arguments, code):
    obs, _ = reg.dispatch(name, arguments)
    assert obs["ok"] is False and obs["error_code"] == code and obs["message"]
    assert len(list(reg.ctx.results)) == 0                 # failures are never stored as results


def test_handler_exception_becomes_tool_failure(prepared):
    def boom(ctx, **kw):
        raise KeyError("sales_dollars")
    reg = T.ToolRegistry(T.ToolContext(prepared), overrides={"aggregate_metric": boom})
    obs = run(reg, "aggregate_metric", metric="dollars", period="2025")
    assert obs["error_code"] == T.TOOL_FAILURE and "KeyError" in obs["message"]


def test_injected_failure_shape_is_normalised(prepared):
    reg = T.ToolRegistry(T.ToolContext(prepared), overrides={
        "aggregate_metric": lambda ctx, **kw: {"ok": False, "error": "SIMULATED_TOOL_FAILURE"}})
    obs = run(reg, "aggregate_metric", metric="dollars", period="2025-Q2")
    assert obs["error_code"] == T.TOOL_FAILURE and obs["message"] == "SIMULATED_TOOL_FAILURE"


def test_describe_dataset_has_no_rows(reg, prepared):
    obs = run(reg, "describe_dataset")
    text = json.dumps(obs)
    assert "consumer checkout sales or consumer demand" in obs["not_in_data"]
    assert "INV-" not in text and len(text) < 12000


def test_profile_raw_view(reg):
    obs = run(reg, "profile_quality", view="raw")
    assert obs["view"] == "raw" and obs["exact_duplicate_rows"] == 4802
    assert any(c["code"] == "RAW_INCLUDES_DUPLICATES" for c in obs["caveats"])


def test_fixture_dataset_needs_no_item(constant_price_fixture):
    reg = T.ToolRegistry(T.ToolContext(constant_price_fixture))
    obs = run(reg, "fit_price_regression", item_no=None)
    assert obs["error_code"] == "GATE_FAILED" and obs["details"]["distinct_x"] == 1


# ---- metric/period source safeguard ----------------------------------------------
def test_assumed_metric_or_period_forces_clarification(reg):
    for field in ("metric_source", "period_source"):
        obs = run(reg, "aggregate_metric", metric="dollars", period="2025", group_by="store",
                  **{field: "assumed"})
        assert obs["error_code"] == NEEDS_CLARIFICATION and "assumed" in obs["message"]
        assert "ask_clarification" in obs["hint"]


def test_context_source_must_match_confirmed_context(reg):
    # no confirmed context at all
    obs = run(reg, "aggregate_metric", metric="dollars", period="2025", metric_source="context")
    assert obs["error_code"] == NEEDS_CLARIFICATION and "no confirmed metric" in obs["message"]
    # confirmed context holds the same value -> accepted
    reg.ctx.context = {"metric": "dollars", "period": "2025"}
    assert run(reg, "aggregate_metric", metric="dollars", period="2025", metric_source="context")["ok"]
    # confirmed context holds bottles; the model switches to dollars but calls it 'context' (P2d)
    reg.ctx.context = {"metric": "bottles", "period": "2025"}
    obs = run(reg, "aggregate_metric", metric="dollars", period="2025", metric_source="context")
    assert obs["error_code"] == NEEDS_CLARIFICATION and "holds metric 'bottles'" in obs["message"]
    # period from context must equal the confirmed period
    obs = run(reg, "aggregate_metric", metric="bottles", period="2025-Q3", metric_source="context",
              period_source="context")
    assert obs["error_code"] == NEEDS_CLARIFICATION and "confirmed context" in obs["message"]


@pytest.mark.parametrize("said,period,ok", [
    ("Total procurement dollars?", "2025", False),                        # no period stated (P2c)
    ("Total procurement dollars in May 2025?", "2025-05", True),
    ("Total procurement dollars in May 2025?", "2025", False),            # year inside "May 2025" is not "2025"
    ("Liters for store 4131 in the last three months of 2025?", "2025-Q4", True),
    ("Liters for store 4131 in the last three months of 2025?", "2025-10-01/2025-12-31", True),
    ("Dollars in the second quarter of 2025?", "2025-Q2", True),
    ("Dollars in the second quarter of 2025?", "2025-Q3", False),
    ("Bottles in the summer of 2025?", "2025-06-01/2025-08-31", False),   # vague season: ask
    ("Bottles in the summer of 2025?", "2025", False),
    ("Who had the most procurement dollars last quarter?", "2025-Q4", False),  # relative: ask
    ("Did procurement dollars move quarter by quarter in 2025?", "2025-Q3", True),  # breakdown of a stated year
    ("Procurement dollars in 2025?", "2025-Q3", False),                   # no breakdown asked
    ("Fine, dollars, and in Q3?", "2025-Q3", True),                       # year-less: dataset year
])
def test_user_period_must_be_the_period_the_user_stated(reg, said, period, ok):
    reg.ctx.user_texts = [said]
    metric = "liters" if "iter" in said else "bottles" if "ottle" in said else "dollars"
    obs = run(reg, "aggregate_metric", metric=metric, period=period)
    assert obs["ok"] is ok, obs.get("message")
    if not ok:
        assert obs["error_code"] == NEEDS_CLARIFICATION and "user_stated_periods" in obs["details"]


def test_compare_periods_accepts_one_period_from_user_and_one_from_context(reg):
    reg.ctx.user_texts = ["Top stores by procurement dollars in 2025-Q1", "How does Q2 compare?"]
    reg.ctx.context = {"metric": "dollars", "period": "2025-Q1"}
    assert run(reg, "compare_periods", metric="dollars", period_a="2025-Q1", period_b="2025-Q2")["ok"]
    obs = run(reg, "compare_periods", metric="dollars", period_a="2025-Q1", period_b="2025-Q4")
    assert obs["error_code"] == NEEDS_CLARIFICATION


def test_source_fields_are_required_by_schema(reg):
    obs, _ = reg.dispatch("aggregate_metric", json.dumps({"metric": "dollars", "period": "2025"}))
    assert obs["error_code"] == "INVALID_ARGUMENT" and "metric_source" in obs["message"]


@pytest.mark.parametrize("question,ok", [
    ("Which stores performed best?", False),
    ("Who had the most sales?", False),                    # "sales" does not name a measure
    ("Top stores by procurement dollars", True),
    ("How much did the stores purchase?", True),
    ("Which store bought the most bottles?", True),
])
def test_user_source_is_verified_against_user_words(reg, question, ok):
    reg.ctx.user_texts = [question + " in 2025"]           # period stated, so only the metric is at issue
    metric = "bottles" if "bottle" in question else "dollars"
    obs = run(reg, "aggregate_metric", metric=metric, period="2025", group_by="store")
    assert obs["ok"] is ok
    if not ok:
        assert obs["error_code"] == NEEDS_CLARIFICATION and "do not name a measure" in obs["message"]


def test_profile_carries_invoice_caveat(reg):
    # The warning travels in the observation the model reads, not only in the tool description.
    obs = run(reg, "profile_quality", view="active")
    assert obs["invoice_grain"]["invoices_with_several_rows"] > 0
    assert any(c["code"] == "INVOICE_NOT_TRANSACTION" for c in obs["caveats"])


def test_fixture_profile_has_no_invoice_caveat(constant_price_fixture):
    obs = run(T.ToolRegistry(T.ToolContext(constant_price_fixture)), "profile_quality", view="active")
    assert "invoice_grain" not in obs
    assert all(c["code"] != "INVOICE_NOT_TRANSACTION" for c in obs["caveats"])


def test_profile_states_missing_value_handling(reg):
    # EVAL10: the model should not need extra aggregate calls to learn that labels don't change totals.
    obs = run(reg, "profile_quality", view="active")
    assert obs["columns_with_missing_values"]["state_bottle_retail"] == 11306
    assert "'Unknown'" in obs["missing_value_handling"]
