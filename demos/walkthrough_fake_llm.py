"""Walkthrough of the six scenarios with a SCRIPTED fake model.

The "model" decisions below (which tool, which arguments, the answer prose)
are written by hand. They demonstrate what Python does with such decisions:
validation, computation, state, retry limits and grounding. They are NOT
evidence of how gpt-4.1-mini will behave - that needs live runs.

    PYTHONPATH=. .venv/bin/python demos/walkthrough_fake_llm.py
"""
import json
import pathlib

from agent.cli import make_request_logger
from agent.data import load_view
from agent.llm import DEFAULT_MODEL, FakeLLM, build_payload, call
from agent.loop import Session, run_turn
from agent.tools import ToolContext, ToolRegistry

OUT = pathlib.Path(__file__).parent / "output"
OUT.mkdir(exist_ok=True)
DS = load_view("prepared")


def new_session(overrides=None):
    return Session(ToolRegistry(ToolContext(DS), overrides=overrides))


def final(answer, rids, assumptions=(), limitations=()):
    return call("final_answer", answer=answer, cited_result_ids=list(rids),
                assumptions=list(assumptions), limitations=list(limitations))


def short(obs: dict) -> str:
    keep = {k: obs[k] for k in ("ok", "result_id", "error_code", "message", "total", "change_pct",
                                "top_n_share_pct", "n", "slope", "r2_in_sample", "status") if k in obs}
    if "table" in obs:
        keep["table[:2]"] = obs["table"][:2]
    if "matches" in obs:
        keep["matches"] = obs["matches"]
    return json.dumps(keep, ensure_ascii=False)


def show(title, session, llm, question):
    print("\n" + "=" * 100 + f"\n{title}\nUSER: {question}")
    before = dict(session.frame)
    r = run_turn(session, llm, question)
    print("--- trace (model decision -> Python result)")
    for e in r.trace:
        if "tool" in e:
            print(f"  step {e['step']}: {e['tool']}({e['arguments']})")
            if e["tool"] not in ("final_answer", "ask_clarification"):
                obs = json.loads(next(m["content"] for m in reversed(session_messages(llm))
                                      if m.get("tool_call_id") and m["content"].find(f'"result_id": "{e.get("result_id")}"') >= 0)) \
                    if e.get("result_id") else None
                print(f"      -> ok={e['ok']} error_code={e['error_code']} result_id={e['result_id']}")
                if obs:
                    print(f"      observation excerpt: {short(obs)}")
            elif e.get("grounding_problems"):
                print(f"      -> grounding problems: {e['grounding_problems']}")
        else:
            print(f"  {e}")
    if session.frame != before:
        print(f"--- frame changed:\n  before: {before}\n  after:  {session.frame}")
    else:
        print("--- frame unchanged")
    print(f"--- model requests made: {len(llm.requests)}")
    print(f"--- OUTPUT [{r.kind}]\n{r.output}")
    return r


def session_messages(llm):
    # Tool observations the loop sent back, recovered from the fake's request log.
    return llm.requests[-1]["messages"] if llm.requests else []


# 1. Ambiguous question -------------------------------------------------------------
s = new_session()
llm = FakeLLM([
    call("aggregate_metric", metric_source="user", period_source="user", metric=None, period=None, group_by="store", filters=None, top_n=None),
    lambda m: call("ask_clarification",
                   question="By 'best', do you mean procurement dollars, bottles or liters, and for which period?",
                   options=["procurement dollars, 2025", "bottles, 2025", "a specific quarter"]),
])
show("1. AMBIGUOUS QUESTION (EVAL08)", s, llm, "Which stores performed best?")

# 2. Numerical comparison -------------------------------------------------------------
s = new_session()
llm = FakeLLM([
    call("compare_periods", metric_source="user", period_source="user", metric="dollars", period_a="2025-Q1", period_b="2025-Q2",
         group_by="store", filters=None, top_n=3),
    final("Procurement dollars rose $38,615.43 (5.61%) from Q1 to Q2 2025. Store 4131 contributed most "
          "of the increase (+$21,113.25); store 4313 fell by $16,329.92.", ["R1"],
          limitations=["Contribution shares are arithmetic, not causes."]),
])
show("2. NUMERICAL COMPARISON", s, llm, "How did procurement dollars change from Q1 to Q2 2025, by store?")

# 3. Follow-up (EVAL09) -----------------------------------------------------------------
s = new_session()
show("3a. FOLLOW-UP, first turn", s, FakeLLM([
    call("aggregate_metric", metric_source="user", period_source="user", metric="dollars", period="2025-Q1", group_by="store", filters=None, top_n=5),
    final("Store 010386 ranked first in Q1 2025 with $102,515.33.", ["R1"])]),
    "Rank the top five included stores by procurement dollars in calendar Q1 2025.")


def copy_frame_change_period(messages):
    frame = json.loads(messages[1]["content"].split(": ", 1)[1])
    return call("aggregate_metric", metric_source="user", period_source="user", metric=frame["metric"], group_by=frame["group_by"],
                top_n=frame["top_n"], filters=None, period="2025-Q2")


llm = FakeLLM([copy_frame_change_period,
               final("In Q2 2025, 010386 still ranked first ($101,934.35); 4131 rose to second.", ["R2"])])
show("3b. FOLLOW-UP, second turn", s, llm, "What about Q2?")
print("--- messages sent for the follow-up (roles and first 160 chars):")
for m in llm.requests[0]["messages"]:
    print(f"  {m['role']:9} {m['content'][:160]!r}")

# 4. Regression ------------------------------------------------------------------------
s = new_session()
llm = FakeLLM([
    call("lookup_values", column="im_desc", query="fireball cinnamon whiskey mini", limit=3),
    call("fit_price_regression", item_no="65013", period="2025", filters=None),
    final("For item 65013 (196 usable records), the fitted slope is 0.9665 bottles per $1 of recorded "
          "state retail price, with in-sample R² 0.0005: price explains essentially none of the variation.",
          ["R2"], limitations=["Only 2 distinct prices; 177 records lacked a price and were excluded."]),
])
show("4. REGRESSION (EVAL11)", s, llm, "For item 65013, regress bottles ordered per record on the recorded "
     "state bottle retail price in 2025.")
payload = build_payload(DEFAULT_MODEL, 0.0, llm.requests[-1]["messages"], llm.requests[-1]["tools"])
log = OUT / "request_example.jsonl"
log.unlink(missing_ok=True)
make_request_logger(str(log))(payload)        # same logger the CLI uses with --log-requests

# 5. Unsupported conclusion (EVAL12), same session -----------------------------------------
llm = FakeLLM([
    final("Yes - a 10% price cut would raise consumer demand by about 8%.", ["R2"]),
    final("No. The regression describes an association in retailer procurement records for one item; "
          "it cannot show that lowering prices increases consumer demand. The slope (0.9665) comes from "
          "only 2 price points and R² is 0.0005. A causal claim would need e.g. randomized or "
          "quasi-experimental price changes and consumer sales data.", ["R2"]),
])
show("5. UNSUPPORTED CONCLUSION (EVAL12)", s, llm,
     "Does your regression prove that lowering prices will increase consumer demand?")

# 6. Injected tool failure (EVAL15) ----------------------------------------------------------
s = new_session(overrides={"aggregate_metric": lambda ctx, **kw: {"ok": False, "error": "SIMULATED_TOOL_FAILURE"}})
llm = FakeLLM([call("aggregate_metric", metric_source="user", period_source="user", metric="dollars", period="2025-Q2", group_by=None, filters=None, top_n=None)],
              repeat_last=True)
show("6. INJECTED TOOL FAILURE (EVAL15)", s, llm, "Show Q2 2025 procurement dollars.")

print(f"\nRequest payload for scenario 4's last call written to {log}")
