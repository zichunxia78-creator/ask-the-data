"""What the agent is doing, in plain language, for the status panel in Live mode.

Built only from real events: the tool calls the model chose, their arguments, and
what each tool returned. Nothing here comes from the model's own narration, so the
panel cannot say the agent is doing something it is not. The agent code is not
changed: the LLM client and the tool registry are wrapped per conversation.

The panel answers six questions:
  1. What does it think I want?          understanding (metric, period, grouping, filters)
  2. Where did each piece come from?     provenance (you said / earlier question / assumed)
  3. What is it doing right now?         the latest action
  4. How far along is it?                step n of max
  5. What will it remember?              the confirmed context, committed only by a verified answer
  6. Can I trust it; does it need me?    outcome and verification
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, List, Optional

ANALYSIS = ("aggregate_metric", "compare_periods", "describe_metric", "fit_price_regression")

SOURCE_TEXT = {"user": "you said", "context": "from an earlier question", "assumed": "assumed"}

ERROR_TEXT = {
    "NEEDS_CLARIFICATION": "needs your input",
    "UNAVAILABLE_PERIOD": "that period is not in the data",
    "GATE_FAILED": "not enough data for this",
    "INVALID_ARGUMENT": "invalid request; retrying",
    "MALFORMED_ARGS": "malformed request; retrying",
    "NOT_FOUND": "not found",
    "UNKNOWN_TOOL": "unknown tool",
    "TOOL_FAILURE": "tool failed",
    "UNSUPPORTED_REQUEST": "the data cannot answer this",
    "DUPLICATE_CALL": "repeated call",
    "GROUNDING_FAILED": "numbers didn't match the results; revising",
}

OUTCOME_TEXT = {
    "answer": "Answered",
    "unverified": "Answered, NOT verified",
    "clarification": "Waiting for you",
    "partial": "Stopped early",
    "error": "Error",
}


def _fmt_period(p: Any) -> str:
    if isinstance(p, dict):
        if p.get("start") or p.get("end"):
            return f"{p.get('start', '?')} to {p.get('end', '?')}"
        return json.dumps(p, ensure_ascii=False)
    return str(p) if p not in (None, "") else "?"


def _fmt_filters(f: Any) -> Optional[str]:
    if not f:
        return None
    if isinstance(f, dict):
        f = {k: v for k, v in f.items() if v not in (None, "", [], {})}
        if not f:
            return None
        return ", ".join(f"{k} = {v if not isinstance(v, list) else ' / '.join(map(str, v))}" for k, v in f.items())
    if isinstance(f, list):
        return ", ".join(map(str, f))
    return str(f)


def describe_action(tool: str, a: Dict[str, Any]) -> str:
    a = a or {}
    m, g = a.get("metric", "?"), a.get("group_by")
    by = f" by {g}" if g else ""
    if tool == "aggregate_metric":
        return f"Totalling {m}{by} for {_fmt_period(a.get('period'))}"
    if tool == "compare_periods":
        return f"Comparing {m}{by}: {_fmt_period(a.get('period_a'))} vs {_fmt_period(a.get('period_b'))}"
    if tool == "describe_metric":
        return f"Describing {m}{by}"
    if tool == "fit_price_regression":
        return f"Testing price vs bottles for item {a.get('item_no', '?')}"
    if tool == "check_coverage":
        return f"Checking whether {_fmt_period(a.get('period'))} is in the data"
    if tool == "lookup_values":
        return f"Looking up '{a.get('query', '?')}' in {a.get('column', '?')}"
    if tool == "profile_quality":
        return "Checking data quality"
    if tool == "describe_dataset":
        return "Reading what the dataset contains"
    if tool == "ask_clarification":
        return "Asking you a question"
    if tool == "final_answer":
        return "Writing the answer; checking every number against the results"
    return f"Calling {tool}"


def understanding(tool: str, a: Dict[str, Any]) -> Dict[str, Any]:
    """The analysis request, as fields with provenance. Group and filters have no
    source field in the tools, so they are marked as the agent's reading."""
    a = a or {}
    psrc = a.get("period_source")
    if tool == "compare_periods":
        period = f"{_fmt_period(a.get('period_a'))} vs {_fmt_period(a.get('period_b'))}"
    elif tool == "fit_price_regression":
        period = _fmt_period(a.get("period")) if a.get("period") else None
    else:
        period = _fmt_period(a.get("period")) if a.get("period") else None
    fields = []
    if a.get("metric"):
        fields.append({"field": "Metric", "value": a["metric"],
                       "source": SOURCE_TEXT.get(a.get("metric_source"), "agent's reading")})
    if tool == "fit_price_regression" and a.get("item_no"):
        fields.append({"field": "Item", "value": str(a["item_no"]), "source": "agent's reading"})
    if period:
        fields.append({"field": "Period", "value": period, "source": SOURCE_TEXT.get(psrc, "agent's reading")})
    fields.append({"field": "Grouping", "value": a.get("group_by") or "none (one total)", "source": "agent's reading"})
    flt = _fmt_filters(a.get("filters"))
    fields.append({"field": "Filters", "value": flt or "none", "source": "agent's reading"})
    if a.get("top_n"):
        fields.append({"field": "Show", "value": f"top {a['top_n']}", "source": "agent's reading"})
    return {"analysis": tool, "fields": fields}


class Observer:
    """Collects events for one conversation. Thread-safe: the turn runs in one
    request thread while the browser polls state from another."""

    def __init__(self, max_steps: int):
        self.max_steps = max_steps
        self._lock = threading.Lock()
        self.running = False
        self.step = 0
        self.events: List[dict] = []
        self.pending: Optional[dict] = None          # this turn's latest analysis request
        self.started = None

    def begin(self):
        with self._lock:
            self.running, self.step, self.events, self.pending = True, 0, [], None
            self.started = time.time()

    def end(self):
        with self._lock:
            self.running = False

    def _add(self, **e):
        e["t"] = round(time.time() - (self.started or time.time()), 1)
        self.events.append(e)

    def thinking(self):
        with self._lock:
            self.step += 1
            self._add(kind="think", text=f"Deciding the next step ({self.step} of {self.max_steps})")

    def chose(self, tool: str, arguments: Optional[str]):
        try:
            a = json.loads(arguments) if arguments else {}
        except (ValueError, TypeError):
            a = {}
        with self._lock:
            self._add(kind="call", tool=tool, text=describe_action(tool, a if isinstance(a, dict) else {}))
            if tool in ANALYSIS and isinstance(a, dict):
                self.pending = understanding(tool, a)

    def result(self, tool: str, obs: dict):
        with self._lock:
            if obs.get("ok"):
                self._add(kind="ok", tool=tool, text=f"Got result {obs.get('result_id')}" if obs.get("result_id")
                          else "Done")
            else:
                code = obs.get("error_code") or "error"
                self._add(kind="error", tool=tool, code=code, text=ERROR_TEXT.get(code, code))

    def snapshot(self) -> dict:
        with self._lock:
            return {"running": self.running, "step": self.step, "max_steps": self.max_steps,
                    "events": list(self.events[-12:]), "pending": self.pending,
                    "elapsed": round(time.time() - self.started, 1) if self.started else None}


class ObservedLLM:
    """Wraps the LLM client: records each step and the tool calls the model chose."""

    def __init__(self, inner, obs: Observer):
        self._inner, self._obs = inner, obs

    def complete(self, messages, tools):
        self._obs.thinking()
        msg = self._inner.complete(messages, tools)
        for tc in getattr(msg, "tool_calls", None) or []:
            self._obs.chose(tc.name, tc.arguments)
        return msg

    def __getattr__(self, name):                     # usage, model, requests ... come from the real client
        return getattr(self._inner, name)


def observe_registry(registry, obs: Observer):
    """Record every real tool execution. Repeated identical calls are served from the
    loop's cache and never reach dispatch, so they show only as the model's choice."""
    inner = registry.dispatch

    def dispatch(name, arguments):
        out, args = inner(name, arguments)
        obs.result(name, out)
        return out, args
    registry.dispatch = dispatch


def memory_text(frame: dict, meta: dict) -> List[dict]:
    if not frame:
        return []
    src = (meta or {}).get("sources", {})
    return understanding(frame.get("analysis", ""), {**frame, **src})["fields"]


EVENT_TEXT = {
    "text_nudged": "Replied in plain text; asked to use a tool",
    "truncated_reply": "Reply was cut off; retrying",
    "text_as_final": "Plain-text reply taken as the answer",
    "llm_error": "The model service failed",
    "scope_flags": "Flagged parts the data cannot answer",
    "context_confirmed": "Saved the context for follow-ups",
    "answer_unverified": "Numbers still didn't match; answer marked NOT verified",
    "dropped_invalid_citations": "Dropped citations to results that don't exist",
    "stop": "Stopped early",
}


def replay_panel(turns: List[dict], max_steps: int = 12) -> List[List[dict]]:
    """Rebuild the panel from a SAVED run, one snapshot per recorded step, so the
    panel can be stepped through in Review runs without calling any model.
    Uses the same wording as the live panel."""
    out, prev_ctx, prev_meta = [], {}, {}
    for t in turns:
        obs = Observer(max_steps)
        obs.begin()
        ctx_known = t.get("confirmed_context") is not None
        frames = []

        def snap(running: bool, memory_ctx, memory_meta, note):
            s = obs.snapshot()
            s.update(running=running, elapsed=None,
                     memory={"fields": memory_text(memory_ctx or {}, memory_meta or {}),
                             "from_turn": (memory_meta or {}).get("turn"), "note": note})
            return s
        before_note = ("Context from an earlier verified answer." if prev_ctx else
                       "Nothing saved yet." if ctx_known else "Not recorded in this run.")
        for s in t.get("steps", []):
            if s.get("step"):
                obs.step = s["step"]
            if s.get("tool"):
                obs.chose(s["tool"], s.get("arguments") if isinstance(s.get("arguments"), str)
                          else json.dumps(s.get("arguments") or {}))
                if s.get("repeat_of"):
                    with obs._lock:
                        obs._add(kind="ok", tool=s["tool"], text=f"Reused result {s['repeat_of']} (same call)")
                elif s["tool"] == "final_answer" and s.get("grounding_problems"):
                    obs.result(s["tool"], {"ok": False, "error_code": "GROUNDING_FAILED"})
                elif s["tool"] not in ("final_answer", "ask_clarification") or not s.get("ok", True):
                    obs.result(s["tool"], {"ok": s.get("ok"), "error_code": s.get("error_code"),
                                           "result_id": s.get("result_id")})
            elif s.get("event"):
                with obs._lock:
                    obs._add(kind="error" if s["event"] in ("llm_error", "truncated_reply", "answer_unverified", "stop")
                             else "ok" if s["event"] == "context_confirmed" else "think",
                             text=EVENT_TEXT.get(s["event"], s["event"].replace("_", " ")))
            else:
                continue
            frames.append(snap(True, prev_ctx, prev_meta, before_note))
        kind = t.get("kind")
        ctx, meta = (t.get("confirmed_context") or {}), (t.get("context_meta") or {})
        if not ctx_known:
            note = "Not recorded in this run."
        elif kind == "answer" and ctx and meta.get("turn") == len(out) + 1:
            note = "Saved by this verified answer; follow-ups will reuse it."
        elif ctx:
            note = "This turn did not save anything; this is from an earlier answer."
        else:
            note = "Nothing saved: no verified answer yet."
        final = snap(False, ctx, meta, note)
        final["outcome"] = {"kind": kind, "label": OUTCOME_TEXT.get(kind, kind)}
        v = t.get("verification")
        if v:
            counts: Dict[str, int] = {}
            for c in v.get("checks", []):
                counts[c["status"]] = counts.get(c["status"], 0) + 1
            final["verification"] = counts
        frames.append(final)
        out.append(frames)
        if ctx_known:
            prev_ctx, prev_meta = ctx, meta
    return out


# ---- answer view for people who don't work with data ------------------------------------------
# Tables and bars are drawn from the tool's own result, so every figure on screen comes from
# Python, not from the model's prose.

def _unit(metric_text: str) -> str:
    m = (metric_text or "").split(" ")[0]
    return {"dollars": "$", "bottles": "bottles", "liters": "liters"}.get(m, "")


def result_view(tool: str, args: Dict[str, Any], obs: Dict[str, Any]) -> Optional[dict]:
    if not obs or not obs.get("table") and obs.get("total") is None and obs.get("total_a") is None:
        return None
    unit = _unit(obs.get("metric", args.get("metric", "")))
    metric = (obs.get("metric") or args.get("metric") or "").split(" ")[0]
    group = obs.get("group_by") or args.get("group_by")
    view: Dict[str, Any] = {"unit": unit, "metric": metric, "group_by": group,
                            "truncated": bool(obs.get("table_truncated")),
                            "rows_total": obs.get("table_rows_total"),
                            "notes": [c.get("text") for c in obs.get("caveats", []) if c.get("text")]}
    if tool == "compare_periods":
        view.update(kind="compare", a=obs.get("period_a"), b=obs.get("period_b"),
                    total_a=obs.get("total_a"), total_b=obs.get("total_b"), change_pct=obs.get("change_pct"),
                    title=f"{metric.capitalize()}: {obs.get('period_a')} vs {obs.get('period_b')}"
                          + (f", by {group}" if group else ""),
                    rows=[{"label": r.get("label") or r.get("key"), "a": r.get("value_a"), "b": r.get("value_b"),
                           "change_pct": r.get("change_pct")} for r in obs.get("table", [])])
        return view
    if tool == "aggregate_metric":
        rows = [{"label": r.get("label") or r.get("key"), "value": r.get("value"), "share_pct": r.get("share_pct"),
                 "change_pct": r.get("change_pct")} for r in obs.get("table", [])]
        top = f"Top {obs['top_n']} " if obs.get("top_n") else ""
        view.update(kind="bars" if rows else "total", total=obs.get("total"),
                    title=(f"{top}{group}s by {metric}, {obs.get('period')}" if group else
                           f"Total {metric}, {obs.get('period')}"),
                    rows=rows)
        return view
    return None
