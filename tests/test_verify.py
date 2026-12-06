"""Per-turn answer verification (ui/verify.py), offline.

Turns are produced by the real agent loop + tools on the prepared data, driven
by a scripted FakeLLM, then verified. The verifier is rule-based: these tests
show what it catches and what it refuses to guess.
"""
import copy
import json

import pytest

from agent.llm import FakeLLM, call
from ui import verify as V
from ui.live import LiveManager, verification_path
from ui.replay_data import load_live

RANK = dict(metric_source="user", period_source="user", metric="dollars", period="2025", group_by="store", top_n=5)
GOOD = ("Store 010386 (DOWNTOWN GAS AND GROCERY) ranked first with $379,985.93 in procurement during 2025, "
        "12.75% of the $2,980,272.55 total for the 20 included stores. Store 4131 was second with $289,458.03. "
        "These are state sales to licensed retailers (procurement), not consumer sales.")


def final(answer, rids=("R1",), limitations=()):
    return call("final_answer", answer=answer, cited_result_ids=list(rids), assumptions=[], limitations=list(limitations))


def run(tmp_path, prepared, turns, script):
    """Run user turns through LiveManager (real loop, real tools, FakeLLM); return manager, conv id, outputs."""
    live = LiveManager(llm_factory=lambda: FakeLLM(script, repeat_last=True), model="fake",
                       out_dir=tmp_path / "live", dataset_loader=lambda: prepared)
    c = live.new_conversation()
    outs = [live.ask(c.id, t) for t in turns]
    return live, c, outs


def by_id(v):
    return {c["id"]: c for c in v["checks"]}


def test_correct_store_ranking_passes_every_check(tmp_path, prepared):
    _, c, outs = run(tmp_path, prepared, ["Which stores performed best?", "Procurement dollars for all of 2025."],
                     [call("ask_clarification", question="Which measure and period?", options=None),
                      call("aggregate_metric", **RANK), final(GOOD)])
    v1, v2 = outs[0]["verification"], outs[1]["verification"]
    assert {ch["status"] for ch in v1["checks"]} == {"not_applicable"}          # clarification turn
    assert outs[1]["turn"]["kind"] == "answer" and v2["coverage"] == "store_ranking"
    st = {k: ch["status"] for k, ch in by_id(v2).items()}
    assert st == {k: "pass" for k in st}, st
    assert set(st) >= {"params.metric", "params.period", "params.group", "recompute.ranking", "recompute.amounts",
                       "recompute.total", "recompute.shares", "faithful.cited", "faithful.amounts", "faithful.shares",
                       "faithful.ranking", "scope.scope", "scope.meaning"}
    assert by_id(v2)["recompute.ranking"]["evidence"]["independent"][0] == "010386"


def test_tool_executed_but_answer_misstates_rank(tmp_path, prepared):
    wrong = GOOD.replace("Store 010386 (DOWNTOWN GAS AND GROCERY) ranked first with $379,985.93",
                         "Store 4131 ranked first with $289,458.03").replace(" Store 4131 was second with $289,458.03.", "")
    _, _, outs = run(tmp_path, prepared, ["Rank stores by procurement dollars for 2025."],
                     [call("aggregate_metric", **RANK), final(wrong)])
    v = by_id(outs[0]["verification"])
    assert [s["error_code"] for s in outs[0]["turn"]["steps"] if s.get("tool") == "aggregate_metric"] == [None]  # Executed
    assert v["recompute.ranking"]["status"] == "pass"            # the tool's numbers are right
    assert v["faithful.ranking"]["status"] == "fail"             # ... the answer is not
    assert "rank 2" in v["faithful.ranking"]["reason"]


def test_wrong_amount_fails_faithfulness(tmp_path, prepared):
    bad = GOOD.replace("$379,985.93", "$389,985.93")
    _, _, outs = run(tmp_path, prepared, ["Rank stores by procurement dollars for 2025."],
                     [call("aggregate_metric", **RANK), final(bad)])
    v = by_id(outs[0]["verification"])
    # The verifier catches it whatever the agent concluded (agent side: tests/test_loop.py grounding tests)
    assert v["faithful.amounts"]["status"] == "fail"
    assert v["faithful.amounts"]["evidence"]["unmatched"][0]["claim"] == "$389,985.93"


def test_missing_scope_and_meaning(tmp_path, prepared):
    _, _, outs = run(tmp_path, prepared, ["Rank stores by procurement dollars for 2025."],
                     [call("aggregate_metric", **RANK), final("Store 010386 ranked first with $379,985.93.")])
    v = by_id(outs[0]["verification"])
    assert v["scope.scope"]["status"] == "fail" and v["scope.meaning"]["status"] == "fail"
    assert v["scope.scope"]["evidence"]["python_caveat_in_output"] is True   # shown, but not by the agent
    assert outs[0]["turn"]["text"] == "Store 010386 ranked first with $379,985.93."   # original answer untouched


def test_follow_up_quarter_takes_year_from_conversation(tmp_path, prepared):
    q2 = dict(RANK, period="2025-Q2", period_source="user")
    _, _, outs = run(tmp_path, prepared, ["Rank the top 5 stores by procurement dollars in 2025.", "What about Q2?"],
                     [call("aggregate_metric", **RANK), final(GOOD), call("aggregate_metric", **q2),
                      lambda m: final("Store 010386 led in 2025-Q2 among the 20 included stores (procurement).", ["R2"])])
    v = by_id(outs[1]["verification"])
    assert v["params.period"]["status"] == "pass", v["params.period"]
    assert v["params.period"]["evidence"]["year_from_earlier_message"] == 2025


def test_independent_recompute_catches_a_wrong_tool_result(prepared):
    """If the tool result itself were wrong, the answer can be faithful to it and still be wrong."""
    from agent import tools as T
    reg = T.ToolRegistry(T.ToolContext(prepared))
    reg.ctx.user_texts = ["Rank stores by procurement dollars for 2025."]
    obs, _ = reg.dispatch("aggregate_metric", json.dumps(RANK))
    tampered = copy.deepcopy(obs)
    tampered["table"][0]["value"] += 1000.0
    results = {"R1": {"tool": "aggregate_metric", "args": RANK, "observation": tampered}}
    v = by_id(V.verify_turn({"kind": "answer", "text": "x", "steps": [], "result_ids": ["R1"]}, results,
                            ["Rank stores by procurement dollars for 2025."]))
    assert v["recompute.amounts"]["status"] == "fail"
    assert v["recompute.amounts"]["evidence"]["mismatches"][0]["store"] == "010386"


def test_period_mismatch_and_ambiguity_unit():
    res = {"R1": {"tool": "aggregate_metric", "args": dict(RANK, period="2025"), "observation": {"table": []}}}
    turn = {"kind": "answer", "text": "", "steps": [], "result_ids": ["R1"]}
    assert by_id(V.verify_turn(turn, res, ["Top stores by dollars in Q2 2025?"]))["params.period"]["status"] == "fail"
    assert by_id(V.verify_turn(turn, res, ["Stores by dollars, Q1 and Q2 2025?"]))["params.period"]["status"] == "cannot_determine"
    assert by_id(V.verify_turn(turn, res, ["Best stores by dollars this summer?"]))["params.period"]["status"] == "cannot_determine"
    assert by_id(V.verify_turn(turn, res, ["Best stores by bottles in 2025?"]))["params.metric"]["status"] == "fail"
    assert by_id(V.verify_turn(turn, res, ["Best stores in 2025?"]))["params.metric"]["status"] == "cannot_determine"


def test_uncovered_answers_are_not_checked(tmp_path, prepared):
    by_q = dict(metric_source="user", period_source="user", metric="dollars", period="2025", group_by="quarter")
    _, _, outs = run(tmp_path, prepared, ["Procurement dollars by quarter in 2025?"],
                     [call("aggregate_metric", **by_q),
                      final("Procurement for the 20 included stores peaked in Q3 2025 at $789,114.01 (state sales to retailers).")])
    v = outs[0]["verification"]
    st = by_id(v)
    assert st["params"]["status"] == st["recompute"]["status"] == st["faithful"]["status"] == "not_checked"
    assert "not implemented" in st["recompute"]["reason"]
    assert "score" not in json.dumps(v).lower() and "accuracy" not in json.dumps(v).lower()


def test_verification_saved_separately_and_shown_in_review(tmp_path, prepared):
    live, c, outs = run(tmp_path, prepared, ["Rank stores by procurement dollars for 2025."],
                        [call("aggregate_metric", **RANK), final(GOOD)])
    rec = json.loads(c.path.read_text())
    assert "verification" not in json.dumps(rec["turns"])                   # the conversation record is unchanged
    side = json.loads(verification_path(c.path).read_text())
    assert side["turns"][0]["turn_index"] == 0 and side["turns"][0]["checks"]
    run_ = load_live(tmp_path / "live")[0]
    assert run_["turns"][0]["verification"]["checks"] == side["turns"][0]["checks"]


def test_verifier_crash_does_not_break_the_turn(tmp_path, prepared, monkeypatch):
    monkeypatch.setattr(V, "verify_turn", lambda *a, **k: 1 / 0)
    _, _, outs = run(tmp_path, prepared, ["Rank stores by procurement dollars for 2025."],
                     [call("aggregate_metric", **RANK), final(GOOD)])
    assert outs[0]["turn"]["kind"] == "answer"
    assert outs[0]["verification"]["checks"][0]["status"] == "not_checked"



def test_word_procurement_alone_does_not_explain_meaning():
    """The screenshot's answer: scope stated, measure named, meaning not explained."""
    res = {"R1": {"tool": "aggregate_metric", "args": RANK, "observation": {"table": []}}}
    ans = "Store 010386 ranked first among the 20 included stores, with $379,985.93 in procurement during 2025."
    turn = {"kind": "answer", "text": ans, "steps": [], "result_ids": ["R1"], "output": ans}
    v = by_id(V.verify_turn(turn, res, ["Rank stores by procurement dollars for 2025."]))
    assert v["scope.scope"]["status"] == "pass"
    assert v["scope.meaning"]["status"] == "fail" and "does not say what it means" in v["scope.meaning"]["reason"]
    ok = dict(turn, text=ans + " These are state sales to licensed retailers, not consumer sales.")
    assert by_id(V.verify_turn(ok, res, ["Rank stores by procurement dollars for 2025."]))["scope.meaning"]["status"] == "pass"


def test_backfill_matches_live_verification_and_leaves_record_alone(tmp_path, prepared):
    _, c, outs = run(tmp_path, prepared, ["Rank stores by procurement dollars for 2025."],
                     [call("aggregate_metric", **RANK), final(GOOD)])
    before = c.path.read_bytes()
    side = verification_path(c.path)
    live_checks = json.loads(side.read_text())["turns"][0]["checks"]
    side.unlink()
    V.verify_record_file(c.path)
    assert c.path.read_bytes() == before
    back = json.loads(side.read_text())["turns"][0]
    assert back["backfilled"] and [(x["id"], x["status"]) for x in back["checks"]] == [(x["id"], x["status"]) for x in live_checks]
    with pytest.raises(FileExistsError):
        V.verify_record_file(c.path)
