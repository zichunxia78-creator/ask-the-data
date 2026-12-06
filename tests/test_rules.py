"""Rule tests on synthetic data: each analysis rule, checked without an LLM."""
import pandas as pd
import pytest

from agent import analytics as an
from agent.analytics import AnalysisError

COV = (pd.Timestamp("2025-01-01"), pd.Timestamp("2025-12-31"))


def err(fn, *a, **kw) -> AnalysisError:
    with pytest.raises(AnalysisError) as exc:
        fn(*a, **kw)
    return exc.value


# ---- U1: missing values fixture -------------------------------------------
def test_missing_fixture_signed_total_unknown_group_and_exclusion(missing_fixture, fixture_expected):
    exp = fixture_expected["missing_values_synthetic"]
    r = an.aggregate(missing_fixture.df, "dollars", group_by="county")
    assert r.total == exp["total_signed_amount"]            # 140, not imputed
    assert r.rows_used == exp["valid_amount_rows"]          # 3
    assert r.rows_excluded_missing_metric == exp["missing_amount_rows"]  # 1, reported
    assert dict(zip(r.table["key"], r.table["value"])) == exp["group_totals"]
    assert {"MISSING_METRIC_EXCLUDED", "NEGATIVE_VALUES_INCLUDED",
            "UNKNOWN_GROUP_PRESENT"} <= set(r.caveats)
    assert r.table["value"].sum() == r.total                # groups reconcile


# ---- U2: constant price fixture --------------------------------------------
def test_constant_price_regression_is_refused(constant_price_fixture, fixture_expected):
    e = err(an.fit_price_regression, constant_price_fixture.df)
    assert e.code == an.GATE_FAILED
    assert e.details["usable_pairs"] == fixture_expected["constant_price_synthetic"]["n"]
    assert e.details["distinct_x"] == fixture_expected["constant_price_synthetic"]["distinct_prices"]
    assert any(g.startswith("ZERO_VARIANCE_X") for g in e.details["failed_gates"])


def test_regression_requires_min_rows(tiny):
    df = tiny.assign(state_bottle_retail=[10.0, 12.0, 11.0, 9.0])
    e = err(an.fit_price_regression, df)
    assert e.code == an.GATE_FAILED and "INSUFFICIENT_ROWS" in e.message


def test_regression_uses_only_positive_pairs():
    df = pd.DataFrame({"state_bottle_retail": [None, 0, 5, 5, 6] + [5, 6] * 20,
                       "sales_bottles": [3, 3, -1, 0, 2] + list(range(1, 41))})
    r = an.fit_price_regression(df)
    assert r.exclusions == {"missing_price": 1, "missing_quantity": 0,
                            "nonpositive_price": 1, "nonpositive_quantity": 2}
    assert r.n == 41 and "OBSERVATIONAL_NOT_CAUSAL" in r.caveats


# ---- U3: coverage ------------------------------------------------------------
@pytest.mark.parametrize("period", ["2024-Q1", "2024", "2026-01"])
def test_out_of_coverage_is_unavailable_not_zero(tiny, period):
    e = err(an.aggregate, tiny, "dollars", period=period, coverage=COV)
    assert e.code == an.UNAVAILABLE_PERIOD
    assert e.details["status"] == "unavailable"


def test_whole_year_is_covered_even_without_jan_1_orders(tiny):
    r = an.aggregate(tiny, "dollars", period="2025", coverage=COV)
    assert r.filter_info.coverage["status"] == "covered"


def test_partial_coverage_is_flagged(tiny):
    r = an.aggregate(tiny, "dollars", period="2024-12-01/2025-01-31", coverage=COV)
    assert "PARTIAL_PERIOD_COVERAGE" in r.caveats


def test_in_coverage_empty_result_is_not_an_error(tiny):
    r = an.aggregate(tiny, "dollars", period="2025-Q3", coverage=COV)
    assert r.empty and r.total is None and "EMPTY_IN_COVERAGE" in r.caveats


# ---- U4: percentage change ----------------------------------------------------
def test_pct_change_undefined_for_zero_baseline():
    assert an.pct_change(10, 0) is None
    assert an.pct_change(110, 100) == pytest.approx(10.0)
    assert an.pct_change(90, 100) == pytest.approx(-10.0)


def test_time_grouping_changes_and_missing_periods(tiny):
    r = an.aggregate(tiny, "dollars", group_by="quarter", period="2025", coverage=COV)
    assert list(r.table["key"]) == ["2025-Q1", "2025-Q2"]
    assert r.table["change_pct"].iloc[0] is None             # no baseline for first period
    assert r.table["change_pct"].iloc[1] == pytest.approx(-100.0)  # Q2 = 0 vs Q1 = 130
    assert "PERIODS_WITHOUT_RECORDS" in r.caveats            # Q3, Q4 have no rows


def test_time_grouping_change_values(tiny):
    r = an.aggregate(tiny, "dollars", group_by="month", period="2025-Q1", coverage=COV)
    assert list(r.table["key"]) == ["2025-01", "2025-02"]
    assert r.table["change_pct"].iloc[1] == pytest.approx((-20 - 150) / 150 * 100)
    assert "PERIODS_WITHOUT_RECORDS" in r.caveats    # March has no rows


# ---- Grouping, labels and ranking -----------------------------------------------
def test_store_grouping_uses_key_and_flags_name_drift(tiny):
    r = an.aggregate(tiny, "dollars", group_by="store", top_n=1)
    assert r.table["key"].tolist() == ["010386", "4001"]   # leading zero kept
    assert r.top_n_total == 100.0
    assert r.top_n_share_pct == pytest.approx(100 / 130 * 100)
    assert "MULTIPLE_LABELS_PER_KEY" in r.caveats
    assert r.table.set_index("key").loc["4001", "label"] == "B STORE"


def test_compare_periods_refuses_unavailable_baseline(tiny):
    e = err(an.compare_periods, tiny, "dollars", "2024-Q2", "2025-Q2", coverage=COV)
    assert e.code == an.UNAVAILABLE_PERIOD


def test_compare_periods_decomposition(tiny):
    r = an.compare_periods(tiny, "dollars", "2025-01", "2025-02", group_by="store", coverage=COV)
    assert r.change_abs == -170.0
    assert r.table["contribution_pct"].sum() == pytest.approx(100.0)
    by_key = r.table.set_index("key")
    # 4001: Jan 50 -> Feb -20 is defined; 010386: Jan 100 -> Feb 0 is -100%.
    assert by_key.loc["4001", "change_pct"] == pytest.approx(-140.0)
    assert by_key.loc["010386", "change_pct"] == pytest.approx(-100.0)


def test_compare_periods_zero_baseline_group_is_none(tiny):
    r = an.compare_periods(tiny, "dollars", "2025-Q1", "2025-Q2", group_by="store", coverage=COV)
    by_key = r.table.set_index("key")
    assert by_key.loc["010386", "change_pct"] == pytest.approx(-100.0)  # 100 -> 0
    assert by_key.loc["4001", "value_a"] == 30.0 and by_key.loc["4001", "value_b"] == 0.0
    assert "DECOMPOSITION_NOT_CAUSAL" in r.caveats


# ---- Argument validation --------------------------------------------------------
@pytest.mark.parametrize("kwargs,code", [
    ({"metric": "profit"}, an.INVALID_ARGUMENT),
    ({"metric": "dollars", "group_by": "customer"}, an.INVALID_ARGUMENT),
    ({"metric": "dollars", "group_by": "quarter", "top_n": 5}, an.INVALID_ARGUMENT),
    ({"metric": "dollars", "group_by": "store", "top_n": 0}, an.INVALID_ARGUMENT),
    ({"metric": "dollars", "filters": {"store_no": ["10386"]}}, an.NOT_FOUND),
    ({"metric": "dollars", "filters": {"invoice_id": ["x"]}}, an.INVALID_ARGUMENT),
    ({"metric": "dollars", "period": "FY2025"}, an.NEEDS_CLARIFICATION),
    ({"metric": "dollars", "period": "last summer"}, an.INVALID_ARGUMENT),
])
def test_invalid_arguments_return_structured_errors(tiny, kwargs, code):
    e = err(an.aggregate, tiny, coverage=COV, **kwargs)
    assert e.code == code
    d = e.to_dict()
    assert d["ok"] is False and d["error_code"] == code and d["message"]


@pytest.mark.parametrize("spec,label,start,end", [
    ("2025", "2025", "2025-01-01", "2025-12-31"),
    ("2025-Q2", "2025-Q2", "2025-04-01", "2025-06-30"),
    ("Q4 2025", "2025-Q4", "2025-10-01", "2025-12-31"),
    ("2025-02", "2025-02", "2025-02-01", "2025-02-28"),
    ("2025-03-01/2025-03-15", "2025-03-01/2025-03-15", "2025-03-01", "2025-03-15"),
])
def test_parse_period(spec, label, start, end):
    p = an.parse_period(spec)
    assert (p.label, str(p.start.date()), str(p.end.date())) == (label, start, end)


def test_lookup_values_finds_items(prepared):
    r = an.lookup_values(prepared.df, "im_desc", "fireball cinnamon whiskey mini", limit=5)
    assert any(m["item_no"] == "65013" for m in r["matches"])
    assert len(r["matches"]) <= 5
