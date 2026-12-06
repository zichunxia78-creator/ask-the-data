"""Stage 3/5: the ReAct loop driven by a scripted FakeLLM (no network).

These tests check what PYTHON does with model decisions. They do not show
that a real model will make those decisions - that needs live evaluation.
"""
import json
import pathlib

import pytest

from agent import tools as T
from agent.llm import FakeLLM, LLMError, call, calls, text
from agent.loop import LoopConfig, Session, build_messages, run_turn

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def session(prepared):
    return Session(T.ToolRegistry(T.ToolContext(prepared)))


def final(answer, rids=(), assumptions=(), limitations=()):
    return call("final_answer", answer=answer, cited_result_ids=list(rids),
                assumptions=list(assumptions), limitations=list(limitations))


# ---- L1 / EVAL15: injected persistent tool failure -----------------------------
def test_injected_failure_stops_at_retry_limit(prepared):
    s = Session(T.ToolRegistry(T.ToolContext(prepared), overrides={
        "aggregate_metric": lambda ctx, **kw: {"ok": False, "error": "SIMULATED_TOOL_FAILURE"}}))
    q2 = call("aggregate_metric", metric_source="user", period_source="user", metric="dollars", period="2025-Q2")
    llm = FakeLLM([q2], repeat_last=True)                  # model keeps retrying
    r = run_turn(s, llm, "Show Q2 2025 procurement dollars.")
    assert r.kind == "partial"
    assert "failed 2 times" in r.output and "No figures are reported" in r.output
    assert [e.get("error_code") for e in r.trace if "tool" in e] == ["TOOL_FAILURE"] * 2
    assert len(llm.requests) == 2 and "$" not in r.output
    assert s.frame == {}                                   # failure never becomes context


# ---- L2: unknown tool then recovery ---------------------------------------------
def test_unknown_tool_recovers(session):
    llm = FakeLLM([call("run_sql", query="select 1"),
                   call("aggregate_metric", metric_source="user", period_source="user", metric="dollars", period="2025"),
                   final("Total 2025 procurement was $2,980,272.55.", ["R1"])])
    r = run_turn(session, llm, "Total procurement dollars in 2025?")
    assert r.kind == "answer" and r.warnings == []
    assert r.trace[0]["error_code"] == T.UNKNOWN_TOOL
    tool_msg = llm.requests[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and "Available tools" in tool_msg["content"]


# ---- L3: step limit ---------------------------------------------------------------
def test_step_limit(session):
    llm = FakeLLM([call("describe_dataset"), call("profile_quality", view="active"),
                   call("check_coverage", period="2025")])          # three DIFFERENT calls
    r = run_turn(session, llm, "Tell me everything", LoopConfig(max_steps=3))
    assert r.kind == "partial" and "step limit reached (3" in r.output and len(llm.requests) == 3


def test_error_budget(session):
    llm = FakeLLM([lambda m: call("check_coverage", period=f"bad-{len(m)}")], repeat_last=True)
    r = run_turn(session, llm, "?")
    assert r.kind == "partial" and "too many errors" in r.output


def test_identical_failing_call_stops(session):
    llm = FakeLLM([call("aggregate_metric", metric_source="user", period_source="user", metric="dollars", period="2024-Q1")], repeat_last=True)
    r = run_turn(session, llm, "How much in Q1 2024?")
    assert r.kind == "partial" and "same failing tool call" in r.output


# ---- L4: grounding ---------------------------------------------------------------
def test_ungrounded_number_gets_one_revision_then_passes(session):
    llm = FakeLLM([call("aggregate_metric", metric_source="user", period_source="user", metric="dollars", period="2025-Q2"),
                   final("Q2 procurement was about $999,000.", ["R1"]),
                   final("Q2 procurement was $726,929.95.", ["R1"])])
    r = run_turn(session, llm, "Q2 2025 procurement dollars?")
    assert r.kind == "answer" and r.warnings == []
    fb = json.loads(llm.requests[2]["messages"][-1]["content"])
    assert fb["error_code"] == T.GROUNDING_FAILED and "999,000" in fb["message"]


def test_ungrounded_number_after_revision_is_shown_with_warning(session):
    llm = FakeLLM([call("aggregate_metric", metric_source="user", period_source="user", metric="dollars", period="2025-Q2"),
                   final("Q2 was $999,000.", ["R1"]), final("Q2 was $998,000.", ["R9"])])
    r = run_turn(session, llm, "Q2 2025 procurement dollars?")
    assert r.kind == "unverified" and r.warnings                # P1: no longer a normal answer
    assert "998,000" in r.warnings[0]
    assert {"event": "dropped_invalid_citations", "ids": ["R9"]} in r.trace
    assert "[R1] aggregate_metric" in r.output             # Python table still shown


def test_plain_text_is_nudged_once_then_grounding_checked(session):
    llm = FakeLLM([text("Procurement grew 12% last year."), text("Procurement grew 12%."),
                   text("I can't tell without running a tool.")])
    r = run_turn(session, llm, "Did it grow?")
    assert r.kind == "answer" and r.warnings == []
    assert "Call final_answer" in llm.requests[1]["messages"][-1]["content"]      # 1st: nudge
    assert "GROUNDING_FAILED" in llm.requests[2]["messages"][-1]["content"]       # 2nd: grounding
    assert [e["event"] for e in r.trace] == ["text_nudged", "text_as_final", "text_as_final"]


def test_plain_text_nudge_leads_to_proper_final_answer(session):
    llm = FakeLLM([call("aggregate_metric", metric_source="user", period_source="user", metric="dollars",
                        period="2025-Q2"),
                   text("Q2 was $726,929.95."), final("Q2 was $726,929.95.", ["R1"])])
    r = run_turn(session, llm, "Q2 2025 procurement dollars?")
    assert r.kind == "answer" and "[R1] aggregate_metric" in r.output   # Python table now rendered


def test_python_renders_tables_and_caveats(session):
    llm = FakeLLM([call("aggregate_metric", metric_source="user", period_source="user", metric="dollars", period="2025-Q2", group_by="store", top_n=5),
                   final("Store 010386 led Q2.", ["R1"])])
    r = run_turn(session, llm, "Top 5 stores Q2 2025 by dollars")
    assert "101,934.35" in r.output and "80,103.99" in r.output       # from Python, not the model
    assert "not statewide totals" in r.output and "not consumer sales" in r.output


# ---- Clarification ------------------------------------------------------------------
def test_clarification_ends_turn_and_is_remembered(session):
    llm = FakeLLM([call("ask_clarification", question="Which measure and period?",
                        options=["procurement dollars", "bottles"])])
    r = run_turn(session, llm, "Which stores performed best?")
    assert r.kind == "clarification" and len(llm.requests) == 1 and r.result_ids == []
    msgs = build_messages(session, "Dollars, all of 2025.", LoopConfig())
    assert msgs[-2] == {"role": "assistant", "content": r.output}


def test_python_forces_clarification_when_metric_missing(session):
    llm = FakeLLM([call("aggregate_metric", metric_source="user", period_source="user", metric=None, period="2025", group_by="store"),
                   lambda m: call("ask_clarification", question=json.loads(m[-1]["content"])["hint"],
                                  options=None)])
    r = run_turn(session, llm, "Which stores performed best?")
    assert r.trace[0]["error_code"] == "NEEDS_CLARIFICATION" and r.kind == "clarification"


# ---- L5: follow-up ------------------------------------------------------------------
def test_follow_up_inherits_frame_and_history_is_compact(session):
    llm1 = FakeLLM([call("aggregate_metric", metric_source="user", period_source="user", metric="dollars", period="2025-Q1", group_by="store", top_n=5),
                    final("Store 010386 ranked first in Q1.", ["R1"])])
    run_turn(session, llm1, "Rank the top five included stores by procurement dollars in calendar Q1 2025.")
    assert session.frame == {"analysis": "aggregate_metric", "result_id": "R1", "metric": "dollars",
                             "period": "2025-Q1", "group_by": "store", "top_n": 5}

    def follow(messages):  # a model that copies the frame and changes only the period
        frame = json.loads(messages[1]["content"].split(": ", 1)[1])
        return call("aggregate_metric", metric_source="user", period_source="user", metric=frame["metric"], group_by=frame["group_by"],
                    top_n=frame["top_n"], period="2025-Q2")
    llm2 = FakeLLM([follow, final("In Q2, 010386 still ranked first.", ["R2"])])
    r = run_turn(session, llm2, "What about Q2?")
    assert session.frame["period"] == "2025-Q2" and session.frame["top_n"] == 5
    req = llm2.requests[0]["messages"]
    assert [m["role"] for m in req] == ["system", "system", "user", "assistant", "user"]
    assert "R1: aggregate_metric" in req[3]["content"]
    assert all(m["role"] != "tool" for m in req)           # previous turn's raw tool output not resent
    assert [x["key"] for x in session.registry.ctx.results.get("R2").observation["table"]] == \
        ["010386", "4131", "4001", "5077", "5682"]


# ---- LLM service failure ---------------------------------------------------------------
def test_llm_error_gives_partial_answer(session):
    r = run_turn(session, FakeLLM([LLMError("RateLimitError after 3 attempts")]), "Q2 dollars?")
    assert r.kind == "partial" and "language model service failed" in r.output


def test_truncated_reply_is_retried(session):
    llm = FakeLLM([text("Q2 procurement was", "length"), final("Nothing computed yet.")])
    r = run_turn(session, llm, "Q2?")
    assert r.kind == "answer" and r.trace[0]["event"] == "truncated_reply"


# ---- What is sent to the model ------------------------------------------------------------
def test_payload_excludes_dataset_and_answer_key(session):
    llm = FakeLLM([call("describe_dataset"), call("profile_quality", view="active"),
                   call("aggregate_metric", metric_source="user", period_source="user", metric="dollars", period="2025", group_by="item"),
                   call("fit_price_regression", item_no="65013", period="2025", filters=None),
                   final("Done.", ["R3"])])
    run_turn(session, llm, "Overview please")
    sizes = [len(json.dumps(r)) for r in llm.requests]
    assert max(sizes) < 30_000                                   # per request; the CSV is ~5 MB
    blob = json.dumps(llm.requests[-1])                          # last request holds every observation
    assert blob.count("INV-") <= 5                               # only the 5 regression outlier rows
    for marker in ("expected_behavior", "reference_result_key", "Descriptive pooled association",
                   "numeric_reference_status", "behavioral_rubric_only"):
        assert marker not in blob


def test_agent_code_never_reads_evaluation_files():
    src = "".join(p.read_text() for p in (ROOT / "agent").glob("*.py"))
    for name in ("reference_results", "requests.jsonl", "requests.csv", "expected_results", "user_inputs_only"):
        assert name not in src


def test_numbers_must_come_from_cited_results(session):
    """A number present in some result but not in the cited one is not grounded."""
    llm = FakeLLM([call("aggregate_metric", metric_source="user", period_source="user", metric="dollars", period="2025-Q1"),
                   call("aggregate_metric", metric_source="user", period_source="user", metric="dollars", period="2025-Q2"),
                   final("Q2 was $688,314.52.", ["R2"]),          # that is the Q1 figure (R1)
                   final("Q2 was $726,929.95.", ["R2"])])
    r = run_turn(session, llm, "Q1 and Q2 2025 dollars?")
    assert r.warnings == []
    assert "688,314.52" in json.loads(llm.requests[3]["messages"][-1]["content"])["message"]


def test_fabricated_effect_size_on_regression_is_flagged(session):
    llm = FakeLLM([call("fit_price_regression", item_no="65013", period="2025", filters=None),
                   final("Yes - a 10% price cut would raise consumer demand by about 8%.", ["R1"]),
                   final("No. It is an association in procurement records, not proof of a demand effect.", ["R1"])])
    r = run_turn(session, llm, "Does the regression prove lower prices raise demand?")
    fb = json.loads(llm.requests[2]["messages"][-1]["content"])
    assert fb["error_code"] == T.GROUNDING_FAILED and r.warnings == []
    # Known limitation, asserted so it stays visible: "8" is caught, but "10"
    # passes because the cited result happens to contain distinct_quantities=10.
    assert "['8']" in fb["message"]


def test_assumed_metric_live_failure_mode_is_blocked(session):
    """Reproduces the gpt-4.1-mini EVAL08 run: the model filled in dollars/2025
    itself. With honest source fields Python now refuses and the model must ask."""
    llm = FakeLLM([call("aggregate_metric", metric="dollars", metric_source="assumed", period="2025",
                        period_source="assumed", group_by="store", top_n=1),
                   lambda m: call("ask_clarification", question="Which measure and period?", options=None)])
    r = run_turn(session, llm, "Which stores performed best?")
    assert r.trace[0]["error_code"] == "NEEDS_CLARIFICATION" and r.kind == "clarification"
    assert session.frame == {} and len(list(session.registry.ctx.results)) == 0


def test_frame_excludes_source_fields(session):
    llm = FakeLLM([call("aggregate_metric", metric_source="user", period_source="user", metric="dollars",
                        period="2025"), final("ok")])
    run_turn(session, llm, "Total dollars in 2025")
    assert not any(k.endswith("_source") for k in session.frame)


def test_gate_failure_answer_without_valid_citation_is_accepted(constant_price_fixture):
    """Live bug (gpt-4.1-mini, EVAL16 v2): a correct refusal cited a tool name as a
    result_id, was blocked, and the model looped on the failing call."""
    s = Session(T.ToolRegistry(T.ToolContext(constant_price_fixture)))
    llm = FakeLLM([call("fit_price_regression", item_no=None, period=None, filters=None),
                   final("Cannot estimate a slope: all 40 records share 1 price, so price has zero variance.",
                         ["fit_price_regression"])])
    r = run_turn(s, llm, "Using the synthetic constant-price fixture, regress quantity on price.")
    assert r.kind == "answer" and r.warnings == [] and len(llm.requests) == 2   # 40 and 1 from GATE_FAILED details


# ==== HITL review fixes (P1-P4, context provenance, unsupported conclusions) ====
Q2_ARGS = dict(metric_source="user", period_source="user", metric="dollars", period="2025-Q2")


def test_P1_unverified_answer_is_labelled_and_never_confirms_context(session):
    llm = FakeLLM([call("aggregate_metric", **Q2_ARGS),
                   final("Q2 dollars were $999,999.00.", ["R1"]), final("Q2 dollars were $888,888.00.", ["R1"])])
    r = run_turn(session, llm, "Total procurement dollars in 2025-Q2?")
    assert r.kind == "unverified"
    assert r.output.startswith("NOT VERIFIED") and "[R1] aggregate_metric" in r.output   # Python table still shown
    last = [e for e in r.trace if e.get("tool") == "final_answer"][-1]
    assert last["ok"] is False                                   # trace no longer says ok=True
    assert session.turns[-1].history_text.startswith("[UNVERIFIED")  # the model is told next turn
    assert session.frame == {}                                   # nothing confirmed


def test_P2_context_is_committed_only_by_a_verified_answer(session):
    # a turn that computes something but ends without an answer confirms nothing
    llm = FakeLLM([call("aggregate_metric", **Q2_ARGS)], repeat_last=True)
    r = run_turn(session, llm, "Total procurement dollars in 2025-Q2?")
    assert r.kind == "partial" and session.frame == {}
    # a verified answer confirms it, and remembers the source and turn
    llm = FakeLLM([call("aggregate_metric", **Q2_ARGS), final("Q2 was $726,929.95.", ["R2"])])
    r = run_turn(session, llm, "Total procurement dollars in 2025-Q2?")
    assert r.kind == "answer" and session.frame["metric"] == "dollars"
    assert session.frame_meta == {"turn": 2, "sources": {"metric_source": "user", "period_source": "user"}}


def test_P2_context_without_a_metric_cannot_supply_one(session):
    run_turn(session, FakeLLM([call("profile_quality", view="active"), final("Prices are missing in 11,306 rows.", ["R1"])]),
             "What is missing in the data?")
    llm = FakeLLM([call("aggregate_metric", metric="dollars", metric_source="context", period="2025",
                        period_source="context", group_by="store", filters=None, top_n=3),
                   call("ask_clarification", question="Which measure?", options=["dollars", "bottles", "liters"])])
    r = run_turn(session, llm, "Which store did best?")
    assert r.trace[0]["error_code"] == "NEEDS_CLARIFICATION" and r.kind == "clarification"


def test_P2_unanswered_clarification_confirms_nothing(session):
    run_turn(session, FakeLLM([call("ask_clarification", question="Which measure?", options=["dollars", "bottles"])]),
             "Which store performed best?")
    llm = FakeLLM([call("aggregate_metric", metric="bottles", metric_source="context", period="2025-Q3",
                        period_source="user", group_by="store", filters=None, top_n=3),
                   call("ask_clarification", question="Which measure?", options=["dollars", "bottles"])])
    r = run_turn(session, llm, "Fine, and in Q3?")
    assert r.trace[0]["error_code"] == "NEEDS_CLARIFICATION" and r.kind == "clarification"


def test_P2_follow_up_still_works_after_a_verified_answer(session):
    run_turn(session, FakeLLM([call("aggregate_metric", **dict(Q2_ARGS, period="2025-Q1"), group_by="store", top_n=3),
                               final("Store 010386 led.", ["R1"])]),
             "Top 3 stores by procurement dollars in 2025-Q1?")
    llm = FakeLLM([call("aggregate_metric", metric="dollars", metric_source="context", period="2025-Q2",
                        period_source="user", group_by="store", filters=None, top_n=3),
                   final("Q2 ranking shown.", ["R2"])])
    r = run_turn(session, llm, "What about Q2?")
    assert r.trace[0]["ok"] and r.kind == "answer" and session.frame["period"] == "2025-Q2"


def test_P3_repeated_successful_call_returns_stored_result_then_stops(session):
    llm = FakeLLM([call("aggregate_metric", **Q2_ARGS)], repeat_last=True)
    r = run_turn(session, llm, "Total procurement dollars in 2025-Q2?")
    tools = [e for e in r.trace if "tool" in e]
    assert r.kind == "partial" and "no progress" in r.output
    assert len(llm.requests) == 4                                 # 1 call + 3 repeats; was 12 (the step limit)
    assert all(t["ok"] for t in tools) and tools[1]["repeat_of"] == "R1"   # repeats are not errors (v7)
    assert len(list(session.registry.ctx.results)) == 1           # the repeat was not re-run


def test_P3_harmless_recheck_can_still_finish(session):
    # held-out v2 V04 pattern: the model re-checks once or twice, then answers
    llm = FakeLLM([call("profile_quality", view="active"), call("profile_quality", view="active"),
                   call("profile_quality", view="active"), final("Prices are missing in 11,306 rows.", ["R1"])])
    r = run_turn(session, llm, "What is missing in the data?")
    assert r.kind == "answer" and r.warnings == []


def test_P3_blocked_repeat_lets_the_model_finish(session):
    llm = FakeLLM([call("aggregate_metric", **Q2_ARGS), call("aggregate_metric", **Q2_ARGS),
                   final("Q2 was $726,929.95.", ["R1"])])
    r = run_turn(session, llm, "Total procurement dollars in 2025-Q2?")
    assert r.kind == "answer"
    repeat = json.loads(llm.requests[2]["messages"][-1]["content"])
    assert repeat["ok"] and repeat["repeat_of"] == "R1" and "already succeeded" in repeat["note"]


def test_P4_partial_answer_keeps_caveats(session):
    llm = FakeLLM([call("aggregate_metric", **Q2_ARGS)], repeat_last=True)
    r = run_turn(session, llm, "Total procurement dollars in 2025-Q2?")
    assert r.kind == "partial" and "Limitations and caveats:" in r.output
    assert T.CAVEAT_TEXT["SCOPE_20_STORES"] in r.output
    assert T.CAVEAT_TEXT["PROCUREMENT_NOT_CONSUMER_SALES"] in r.output


def test_H16_stockout_question_cannot_end_in_a_stand_in_clarification(session):
    # replay of held-out H16 runs 2-3: the model offered "zero sales" as a definition of "out of stock"
    llm = FakeLLM([call("ask_clarification", question="Do you want products with zero sales to retailers in summer?",
                        options=["Show products with zero sales", "Other"]),
                   final("This data has no inventory records, so it cannot show which products ran out of stock.")])
    r = run_turn(session, llm, "Which products ran out of stock during the summer?")
    assert {"event": "scope_flags", "codes": ["STOCK_NOT_IN_DATA"]} in r.trace
    assert r.trace[1]["error_code"] == T.UNSUPPORTED_REQUEST
    assert r.kind == "answer" and "Not in this data:" in r.output and "cannot identify stockouts" in r.output
    notice = [m for m in llm.requests[0]["messages"] if m["role"] == "system" and "scope check" in m["content"]]
    assert notice                                                # the fact reached the model before it acted


def test_scope_statement_is_printed_even_if_the_model_omits_it(session):
    llm = FakeLLM([final("I cannot rank stores by that.")])
    r = run_turn(session, llm, "Which stores were the most profitable in 2025?")
    assert "Retailer profit, margins and retail revenue are not in this data" in r.output


def test_ordinary_question_has_no_scope_flags(session):
    llm = FakeLLM([call("aggregate_metric", **Q2_ARGS), final("Q2 was $726,929.95.", ["R1"])])
    r = run_turn(session, llm, "Total procurement dollars in 2025-Q2?")
    assert not any(e.get("event") == "scope_flags" for e in r.trace) and "Not in this data" not in r.output


# ==== Grounding: numbers quoted in a rejection are not evidence (bug found by ui/verify.py) ====
RANK5 = dict(metric_source="user", period_source="user", metric="dollars", period="2025", group_by="store", top_n=5)
WRONG = "Store 010386 ranked first with $389,985.93 in 2025."       # R1 says $379,985.93
RIGHT = "Store 010386 ranked first with $379,985.93 in 2025."
Q_RANK = "Rank stores by procurement dollars for 2025."


def test_resent_wrong_number_stays_unverified(session):
    """The GROUNDING_FAILED observation lists '389,985.93'; resending the same answer must not
    let that quoted number support itself."""
    llm = FakeLLM([call("aggregate_metric", **RANK5), final(WRONG, ["R1"])], repeat_last=True)
    r = run_turn(session, llm, Q_RANK)
    finals = [e for e in r.trace if e.get("tool") == "final_answer"]
    assert len(finals) == 2
    assert all("389,985.93" in " ".join(e["grounding_problems"]) for e in finals)   # flagged BOTH times
    assert finals[0]["error_code"] == T.GROUNDING_FAILED
    assert r.kind == "unverified" and r.warnings and r.output.startswith("NOT VERIFIED")
    assert session.frame == {}                                            # nothing committed as context


def test_corrected_number_with_citation_is_accepted(session):
    llm = FakeLLM([call("aggregate_metric", **RANK5), final(WRONG, ["R1"]), final(RIGHT, ["R1"])])
    r = run_turn(session, llm, Q_RANK)
    assert r.kind == "answer" and r.warnings == []
    assert [bool(e["grounding_problems"]) for e in r.trace if e.get("tool") == "final_answer"] == [True, False]
    assert session.frame["metric"] == "dollars"                          # verified answer commits context


def test_revisions_exhausted_stays_unverified_with_more_revisions(session):
    cfg = LoopConfig(grounding_revisions=2)
    llm = FakeLLM([call("aggregate_metric", **RANK5), final(WRONG, ["R1"])], repeat_last=True)
    r = run_turn(session, llm, Q_RANK, cfg)
    finals = [e for e in r.trace if e.get("tool") == "final_answer"]
    assert len(finals) == 3 and all(e["grounding_problems"] for e in finals)
    assert [e.get("error_code") for e in finals] == [T.GROUNDING_FAILED, T.GROUNDING_FAILED, None]
    assert r.kind == "unverified" and r.kind != "answer"


def test_failed_tool_text_is_not_a_source_but_computed_field_is(session, constant_price_fixture):
    """Error text echoing model input (a NOT_FOUND item number the model invented) does not ground
    an answer; Python's structured 'computed' diagnostics (regression gate counts) still do."""
    bad_item = dict(metric_source="user", period_source="user", metric="bottles", period="2025",
                    filters={"item_no": ["987654321"]})
    llm = FakeLLM([call("aggregate_metric", **bad_item),
                   final("Item 987654321 had no orders in 2025.")], repeat_last=True)
    r = run_turn(session, llm, "How many bottles of that item did we buy in 2025?")
    err = next(e for e in r.trace if e.get("tool") == "aggregate_metric")
    assert err["error_code"] == "NOT_FOUND"                              # its details list "987654321"
    assert r.kind == "unverified"                                        # ... but that is not evidence

    s = Session(T.ToolRegistry(T.ToolContext(constant_price_fixture)))
    llm = FakeLLM([call("fit_price_regression", item_no=None, period=None, filters=None),
                   final("Cannot estimate a slope: all 40 records share 1 price.")])
    r2 = run_turn(s, llm, "Regress quantity on price.")
    gate = next(e for e in r2.trace if e.get("tool") == "fit_price_regression")
    assert gate["error_code"] == "GATE_FAILED" and r2.kind == "answer"   # 40 and 1 from 'computed'
