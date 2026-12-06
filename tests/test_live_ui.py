"""Live mode ("Try the agent") of ui/replay_server.py, tested offline.

The real HTTP server runs on a free local port; the LLM is a scripted FakeLLM
injected through LiveManager(llm_factory=...). No network, no API key, no cost.
These tests check the interface plumbing (sessions, busy guard, records, key
handling). They say nothing about how a real model behaves.
"""
import json
import threading
import urllib.error
import urllib.request

import pytest

from agent.llm import FakeLLM, LLMError, call
from ui.live import LiveManager, scrub
from ui.replay_server import make_server

SECRET = "sk-test-THIS-MUST-NEVER-REACH-THE-BROWSER-123"

Q2_STORES = dict(metric_source="user", period_source="user", metric="dollars", period="2025",
                 group_by="store", top_n=5)


def final(answer, rids=(), limitations=()):
    return call("final_answer", answer=answer, cited_result_ids=list(rids), assumptions=[],
                limitations=list(limitations))


def clarification_then_answer():
    """Turn 1 asks; turn 2 (after the user's reply) ranks stores and answers."""
    return FakeLLM([
        call("ask_clarification", question="Which measure and period should define 'best'?",
             options=["procurement dollars", "bottles", "liters"]),
        call("aggregate_metric", **Q2_STORES),
        lambda m: final("Store 010386 ranked first by procurement dollars in 2025 (see R1).", ["R1"],
                        ["Covers only the 20 included stores."]),
    ])


class Env:
    def __init__(self, tmp_path, prepared, scripts):
        self.scripts = list(scripts)
        self.live = LiveManager(llm_factory=lambda: self.scripts.pop(0), model="fake-llm",
                                out_dir=tmp_path / "live_runs", dataset_loader=lambda: prepared)
        self.reviews = tmp_path / "reviews.jsonl"
        self.srv = make_server(0, self.reviews, self.live)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.raw = []                                   # every response body, to search for the key
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def req(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        r = urllib.request.Request(self.base + path, data=data, method="POST" if body is not None else "GET",
                                   headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                text, code = resp.read().decode(), resp.status
        except urllib.error.HTTPError as e:
            text, code = e.read().decode(), e.code
        self.raw.append(text)
        return code, json.loads(text)

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def env_factory(tmp_path, prepared, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    made = []

    def make(*scripts):
        e = Env(tmp_path, prepared, scripts)
        made.append(e)
        return e
    yield make
    for e in made:
        e.close()


def test_status_never_exposes_the_key(env_factory):
    e = env_factory()
    code, st = e.req("/api/live/status")
    assert code == 200 and st["enabled"] and st["llm_ready"] and st["model"] == "fake-llm"
    assert SECRET not in json.dumps(st) and "OPENAI_API_KEY" not in json.dumps(st)


def test_clarification_then_follow_up_in_one_session(env_factory, tmp_path):
    e = env_factory(clarification_then_answer())
    _, c = e.req("/api/live/new", {})
    cid = c["conversation_id"]

    code, t1 = e.req("/api/live/message", {"conversation_id": cid, "message": "Which stores performed best?"})
    assert code == 200 and t1["turn"]["kind"] == "clarification" and t1["results"] == []
    assert "Which measure" in t1["turn"]["text"]

    code, t2 = e.req("/api/live/message", {"conversation_id": cid, "message": "Procurement dollars, all of 2025."})
    turn = t2["turn"]
    assert code == 200 and turn["kind"] == "answer", turn
    assert turn["result_ids"] == ["R1"] and t2["results"][0]["result_id"] == "R1"
    r1 = t2["results"][0]
    assert r1["tool"] == "aggregate_metric" and "010386" in r1["rendered"]
    assert {c["code"] for c in r1["caveats"]} >= {"SCOPE_20_STORES", "PROCUREMENT_NOT_CONSUMER_SALES"}
    assert "Limitations and caveats" in turn["output"] and turn["warnings"] == []
    assert turn["confirmed_context"]["metric"] == "dollars"          # context committed by the verified answer
    assert [s["tool"] for s in turn["steps"] if "tool" in s] == ["aggregate_metric", "final_answer"]

    # saved record: same conversation file, both turns, results, no grade, no key
    files = [f for f in (tmp_path / "live_runs").glob("*/*.json") if not f.name.endswith(".verification.json")]
    assert len(files) == 1
    assert files[0].with_name(files[0].stem + ".verification.json").exists()   # verification saved separately
    rec = json.loads(files[0].read_text())
    assert [t["kind"] for t in rec["turns"]] == ["clarification", "answer"]
    assert rec["graded"] is False and rec["answer_key"] is None and "R1" in rec["results"]
    assert SECRET not in files[0].read_text()


def test_sessions_are_independent(env_factory):
    e = env_factory(clarification_then_answer(), FakeLLM([call("ask_clarification", question="Which period?", options=None)]))
    _, a = e.req("/api/live/new", {})
    _, b = e.req("/api/live/new", {})
    assert a["conversation_id"] != b["conversation_id"]
    e.req("/api/live/message", {"conversation_id": a["conversation_id"], "message": "Which stores performed best?"})
    _, ta = e.req("/api/live/message", {"conversation_id": a["conversation_id"], "message": "Procurement dollars, all of 2025."})
    assert ta["turn"]["confirmed_context"]["metric"] == "dollars"
    _, tb = e.req("/api/live/message", {"conversation_id": b["conversation_id"], "message": "How did sales go?"})
    assert tb["turn"]["kind"] == "clarification" and tb["turn"]["confirmed_context"] == {}   # nothing leaked from A
    sa = e.live.get(a["conversation_id"]).session
    sb = e.live.get(b["conversation_id"]).session
    assert "R1" in sa.registry.ctx.results and "R1" not in sb.registry.ctx.results


def test_new_conversation_resets_context(env_factory):
    e = env_factory(clarification_then_answer(), FakeLLM([call("ask_clarification", question="Which measure?", options=None)]))
    _, a = e.req("/api/live/new", {})
    e.req("/api/live/message", {"conversation_id": a["conversation_id"], "message": "Which stores performed best?"})
    e.req("/api/live/message", {"conversation_id": a["conversation_id"], "message": "Procurement dollars, all of 2025."})
    _, b = e.req("/api/live/new", {})
    sb = e.live.get(b["conversation_id"]).session
    assert sb.frame == {} and sb.turns == []


def test_second_message_while_running_is_rejected(env_factory):
    gate, entered = threading.Event(), threading.Event()

    def slow(messages):
        entered.set()
        gate.wait(10)
        return call("ask_clarification", question="Which measure?", options=None)

    e = env_factory(FakeLLM([slow]))
    _, c = e.req("/api/live/new", {})
    cid = c["conversation_id"]
    first = {}
    th = threading.Thread(target=lambda: first.update(r=e.req("/api/live/message", {"conversation_id": cid, "message": "Best stores?"})))
    th.start()
    assert entered.wait(10)
    code, out = e.req("/api/live/message", {"conversation_id": cid, "message": "again"})
    assert code == 409 and "still running" in out["error"]
    gate.set()
    th.join(10)
    assert first["r"][0] == 200 and len(e.live.get(cid).turns) == 1     # the rejected message was not run


def test_live_runs_appear_in_review_ungraded(env_factory):
    e = env_factory(clarification_then_answer())
    _, c = e.req("/api/live/new", {})
    e.req("/api/live/message", {"conversation_id": c["conversation_id"], "message": "Which stores performed best?"})
    _, t2 = e.req("/api/live/message", {"conversation_id": c["conversation_id"], "message": "Procurement dollars, all of 2025."})
    rid = t2["review_run_id"]
    _, runs = e.req("/api/runs")
    row = next(r for r in runs if r["id"] == rid)
    assert row["set"].startswith("Live sessions") and row["outcomes"] == ["not_checked"] and row["answer_key"] == "not_checked"
    assert row["kinds"] == ["clarification", "answer"]
    _, run = e.req("/api/run?id=" + urllib.request.quote(rid, safe=""))
    assert run["grades"][0]["grader"] == "none" and "not graded" in run["grades"][0]["reason"].lower()
    assert "accuracy" not in json.dumps(run).lower()
    code, saved = e.req("/api/review", {"run_id": rid, "decision": "agree", "reason": "offline test", "reviewer": "test"})
    assert code == 200 and saved["saved"]["reviewed_turns"] == 2
    assert e.reviews.exists()                         # written to the scratch file given to the server


def test_llm_error_is_reported_and_key_scrubbed(env_factory):
    e = env_factory(FakeLLM([LLMError(f"AuthenticationError: Incorrect API key provided: {SECRET}")]))
    _, c = e.req("/api/live/new", {})
    code, out = e.req("/api/live/message", {"conversation_id": c["conversation_id"], "message": "Total dollars in 2025?"})
    # run_turn turns an LLM failure into a truthful partial answer with no figures
    assert code == 200 and out["turn"]["kind"] == "partial" and out["results"] == []
    assert "[REDACTED]" in out["turn"]["output"] and SECRET not in json.dumps(out)
    assert e.live.get(c["conversation_id"]).session.frame == {}
    assert all(SECRET not in body for body in e.raw)


def test_bad_requests(env_factory):
    e = env_factory(FakeLLM([]))
    assert e.req("/api/live/message", {"conversation_id": "nope", "message": "hi"})[0] == 404
    _, c = e.req("/api/live/new", {})
    assert e.req("/api/live/message", {"conversation_id": c["conversation_id"], "message": "   "})[0] == 400
    assert e.req("/api/live/message", {"conversation_id": c["conversation_id"], "message": "x" * 5000})[0] == 400


def test_missing_key_gives_clear_error(tmp_path, prepared, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    live = LiveManager(out_dir=tmp_path / "live", dataset_loader=lambda: prepared)   # real client factory
    assert live.status()["llm_ready"] is False
    srv = make_server(0, tmp_path / "r.jsonl", live)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/live/new", data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(r, timeout=10)
        assert ei.value.code == 503 and "OPENAI_API_KEY" in json.loads(ei.value.read())["error"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_scrub():
    assert scrub(f"bad key {SECRET} and Bearer abc.def") == "bad key [REDACTED] and [REDACTED]"


# ---- agent status panel (GET /api/live/state) -----------------------------------------------

def test_state_endpoint_shows_understanding_provenance_and_memory(env_factory):
    env = env_factory(clarification_then_answer())
    code, out = env.req("/api/live/new", {})
    cid = out["conversation_id"]
    code, st = env.req(f"/api/live/state?id={cid}")
    assert code == 200 and st["running"] is False and st["turns"] == 0
    assert st["memory"]["fields"] == [] and "verified" in st["memory"]["note"]

    env.req("/api/live/message", {"conversation_id": cid, "message": "Which stores performed best?"})
    code, st = env.req(f"/api/live/state?id={cid}")
    assert st["outcome"]["kind"] == "clarification" and st["outcome"]["label"] == "Waiting for you"
    assert st["pending"] is None and st["memory"]["fields"] == []          # nothing verified, nothing remembered

    env.req("/api/live/message", {"conversation_id": cid, "message": "procurement dollars in 2025"})
    code, st = env.req(f"/api/live/state?id={cid}")
    assert st["outcome"]["kind"] == "answer" and st["running"] is False
    fields = {f["field"]: f for f in st["pending"]["fields"]}
    assert fields["Metric"]["value"] == "dollars" and fields["Metric"]["source"] == "you said"
    assert fields["Period"]["value"] == "2025" and fields["Grouping"]["source"] == "agent's reading"
    texts = [e["text"] for e in st["events"]]
    assert "Totalling dollars by store for 2025" in texts and "Got result R1" in texts
    mem = {f["field"]: f["value"] for f in st["memory"]["fields"]}
    assert mem["Metric"] == "dollars" and mem["Period"] == "2025" and st["memory"]["from_turn"] == 2
    assert st["verification"]                                               # independent check counts


def test_state_reports_running_while_a_turn_is_in_progress(env_factory):
    gate, release = threading.Event(), threading.Event()

    def slow(messages):
        gate.set()
        release.wait(10)
        return final("No numbers here.")
    env = env_factory(FakeLLM([call("aggregate_metric", **Q2_STORES), slow]))
    cid = env.req("/api/live/new", {})[1]["conversation_id"]
    t = threading.Thread(target=env.req, args=("/api/live/message", {"conversation_id": cid,
                                                                     "message": "Total procurement dollars by store in 2025"}))
    t.start()
    assert gate.wait(10)
    code, st = env.req(f"/api/live/state?id={cid}")
    release.set(); t.join(10)
    assert code == 200 and st["running"] is True and st["step"] == 2 and st["outcome"] is None
    assert any(e["kind"] == "ok" for e in st["events"])


def test_state_unknown_conversation_and_no_key_leak(env_factory):
    env = env_factory()
    code, _ = env.req("/api/live/state?id=nope")
    assert code == 404
    assert not any(SECRET in r for r in env.raw)


def test_replay_panel_rebuilt_from_saved_run_without_a_model(env_factory):
    env = env_factory(clarification_then_answer())
    cid = env.req("/api/live/new", {})[1]["conversation_id"]
    env.req("/api/live/message", {"conversation_id": cid, "message": "Which stores performed best?"})
    out = env.req("/api/live/message", {"conversation_id": cid, "message": "procurement dollars in 2025"})[1]
    code, run = env.req("/api/run?id=" + urllib.request.quote(out["review_run_id"]))
    assert code == 200 and len(run["panel"]) == 2                       # one list of frames per turn
    t1, t2 = run["panel"]
    assert t1[-1]["outcome"]["kind"] == "clarification" and t1[-1]["memory"]["fields"] == []
    mid = t2[0]                                                         # after the first recorded step of turn 2
    assert mid["running"] is True and mid["pending"]["fields"][0]["value"] == "dollars"
    assert mid["memory"]["fields"] == []                                # nothing remembered until the answer is verified
    end = t2[-1]
    assert end["outcome"]["kind"] == "answer" and {f["field"]: f["value"] for f in end["memory"]["fields"]}["Period"] == "2025"
    assert "Saved by this verified answer" in end["memory"]["note"]


def test_answer_view_tables_come_from_the_tool_result(env_factory):
    env = env_factory(clarification_then_answer())
    cid = env.req("/api/live/new", {})[1]["conversation_id"]
    env.req("/api/live/message", {"conversation_id": cid, "message": "Which stores performed best?"})
    out = env.req("/api/live/message", {"conversation_id": cid, "message": "procurement dollars in 2025"})[1]
    v = out["results"][0]["view"]
    obs = env.live.get(cid).session.registry.ctx.results.get("R1").observation
    assert v["kind"] == "bars" and v["unit"] == "$" and len(v["rows"]) == 5
    assert [r["value"] for r in v["rows"]] == [r["value"] for r in obs["table"]]     # same numbers, not re-typed
    assert v["total"] == obs["total"] and v["notes"]
