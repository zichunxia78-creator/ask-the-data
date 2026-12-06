"""Stages 3 + 5: our own ReAct loop and conversation state.

One user turn:
    build messages (system prompt, confirmed frame, compact history, question)
    repeat up to max_steps:
        model -> assistant message (tool calls or text)
        Python runs each tool call, appends a role="tool" observation
        terminal tools (ask_clarification / final_answer) end the turn
    stop early on repeated tool failure, repeated identical calls (no progress) or too
    many errors -> truthful partial answer that keeps the caveats

Turn outcomes (TurnResult.kind):
    answer         final answer whose numbers were all found in cited results
    unverified     final answer with numbers Python could not match (labelled, not trusted)
    clarification  the agent asked the user
    partial        the agent stopped; completed results and their caveats are shown

What the LLM decides: which tool, which arguments, when to stop, wording.
What Python decides: whether arguments are valid, every number, caveats,
whether the answer's numbers are grounded, when to give up, and what
context survives between turns: the analysis context is committed only by a
verified answer, and each field remembers where it came from.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from agent import scope
from agent.grounding import unverified_numbers
from agent.llm import LLMClient, LLMError
from agent.prompt import render_system_prompt
from agent.tools import (ANALYSIS_TOOLS, CAVEAT_TEXT, DUPLICATE_CALL, GROUNDING_FAILED, TOOL_FAILURE,
                         UNSUPPORTED_REQUEST, ToolRegistry, error)


@dataclass
class LoopConfig:
    max_steps: int = 12              # model calls per user turn (8 was too few for OPS02)
    max_tool_failures: int = 2       # TOOL_FAILURE attempts per tool per turn
    max_errors_per_turn: int = 4     # any ok=false observations per turn
    max_identical_failures: int = 2  # same failing call (name + args) per turn
    max_identical_successes: int = 3 # same SUCCESSFUL call repeated this many times -> stop (no progress).
                                     # Repeats get the stored result back (not re-run, not an error).
    grounding_revisions: int = 1     # chances to fix unverified numbers
    text_nudges: int = 1             # times a plain-text reply is sent back for a proper tool call
    history_turns: int = 6           # previous turns sent to the model


@dataclass
class Turn:
    user: str
    kind: str                        # answer | unverified | clarification | partial
    history_text: str                # what the model sees of this turn later
    result_ids: List[str]


@dataclass
class TurnResult:
    kind: str
    text: str                        # model's prose (or Python's partial message)
    output: str                      # what the CLI prints (prose + Python tables + caveats)
    result_ids: List[str]
    warnings: List[str]
    trace: List[dict]


@dataclass
class Session:
    registry: ToolRegistry
    frame: Dict[str, Any] = field(default_factory=dict)   # analysis setup confirmed by the last VERIFIED answer
    # Where each confirmed field came from: {"turn": n, "sources": {"metric_source": "user", ...}}
    frame_meta: Dict[str, Any] = field(default_factory=dict)
    turns: List[Turn] = field(default_factory=list)
    # Always-allowed number sources: system prompt + everything the user typed.
    # Tool results count only if the answer cites them (see check_final).
    sources: List[str] = field(default_factory=list)
    last_trace: List[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        ctx = self.registry.ctx
        cov = ctx.ds.coverage
        cov_text = f"{cov[0].date()} to {cov[1].date()}" if cov else "see describe_dataset"
        self.system_prompt = render_system_prompt(ctx.ds.description, cov_text)
        # Dataset facts only - NOT the whole prompt, whose numbered rules
        # ("8. Finish with ...") would otherwise ground arbitrary small numbers.
        self._facts = f"{ctx.ds.description} Coverage {cov_text}. Rows: {len(ctx.ds.df)}."
        self.sources.append(self._facts)

    def reset(self) -> None:
        self.frame, self.frame_meta, self.turns, self.last_trace = {}, {}, [], []
        self.sources = [self._facts]


# --------------------------------------------------------------------------
# Messages sent to the model
# --------------------------------------------------------------------------
def build_messages(session: Session, user_text: str, config: LoopConfig) -> List[dict]:
    shown = dict(session.frame, confirmed_in_turn=session.frame_meta.get("turn")) if session.frame else {}
    frame_note = ("Confirmed analysis context (set by Python from the last verified answer): "
                  + json.dumps(shown, sort_keys=True)) if session.frame else \
        "Confirmed analysis context: none yet."
    msgs = [{"role": "system", "content": session.system_prompt},
            {"role": "system", "content": frame_note}]
    for t in session.turns[-config.history_turns:]:
        msgs.append({"role": "user", "content": t.user})
        msgs.append({"role": "assistant", "content": t.history_text})
    msgs.append({"role": "user", "content": user_text})
    return msgs


def _frame_from(tool: str, args: dict, rid: str) -> tuple:
    """Candidate context from one successful analysis call: (frame, sources).
    It becomes the confirmed context only if the turn ends in a verified answer."""
    frame = {"analysis": tool, "result_id": rid}
    sources = {k: v for k, v in args.items() if k.endswith("_source") and v}
    for k, v in args.items():
        if k.endswith("_source"):
            continue
        if k == "filters" and v:
            v = {fk: fv for fk, fv in v.items() if fv} or None
        if v not in (None, [], {}):
            frame[k] = v
    return frame, sources


# --------------------------------------------------------------------------
# Rendering (Python prints numbers; the model only writes prose)
# --------------------------------------------------------------------------
_SCALARS = ("period", "period_a", "period_b", "status", "total", "total_a", "total_b", "change_abs",
            "change_pct", "top_n_total", "top_n_share_pct", "rows_matched", "rows_used",
            "rows_excluded_missing_metric", "negative_rows", "n", "rows_considered", "exclusions",
            "distinct_prices", "slope", "intercept", "r2_in_sample", "outlier_count")


def _fmt(v: Any) -> str:
    if isinstance(v, float):
        return f"{v:,.2f}" if abs(v) >= 100 else f"{v:.4g}"
    if isinstance(v, int) and not isinstance(v, bool):
        return f"{v:,}"
    return "" if v is None else str(v)


def render_table(rows: List[dict]) -> str:
    if not rows:
        return "  (no rows)"
    cols = list(rows[0])
    cells = [[_fmt(r.get(c)) for c in cols] for r in rows]
    widths = [max(len(c), *(len(row[i]) for row in cells)) for i, c in enumerate(cols)]
    line = lambda vals: "  " + "  ".join(v.rjust(w) for v, w in zip(vals, widths))
    return "\n".join([line(cols)] + [line(r) for r in cells])


def render_result(session: Session, rid: str) -> str:
    r = session.registry.ctx.results.get(rid)
    obs = r.observation
    shown = {k: v for k, v in r.args.items() if v not in (None, [], {})}
    parts = [f"[{rid}] {r.tool} {json.dumps(shown, sort_keys=True)}"]
    scal = [f"{k}={_fmt(obs[k]) if not isinstance(obs[k], dict) else obs[k]}" for k in _SCALARS
            if k in obs and obs[k] is not None]
    if scal:
        parts.append("  " + ", ".join(scal))
    for key in ("table", "by_price", "matches"):
        if obs.get(key):
            parts.append(render_table(obs[key]))
            if obs.get("table_truncated"):
                parts.append(f"  ... {obs['table_rows_total']} rows in total (full result kept as {rid})")
    return "\n".join(parts)


def _caveat_lines(session: Session, rids: List[str]) -> List[str]:
    seen: List[str] = []
    for rid in rids:
        for c in session.registry.ctx.results.get(rid).observation.get("caveats", []):
            if c["code"] not in seen:
                seen.append(c["code"])
    return [f"- {CAVEAT_TEXT.get(c, c)}" for c in seen]


def _scope_lines(codes: List[str]) -> List[str]:
    return (["", "Not in this data:"] + [f"- {scope.statement(c)}" for c in codes]) if codes else []


def render_answer(session: Session, args: dict, rids: List[str], warnings: List[str],
                  scope_codes: List[str] = ()) -> str:
    out = [args["answer"].strip()] + _scope_lines(list(scope_codes))
    if rids:
        out += ["", "Results computed by Python:"] + [render_result(session, r) for r in rids]
    if args.get("assumptions"):
        out += ["", "Assumptions:"] + [f"- {a}" for a in args["assumptions"]]
    lims = list(args.get("limitations") or [])
    cav = _caveat_lines(session, rids)
    if lims or cav:
        out += ["", "Limitations and caveats:"] + [f"- {x}" for x in lims] + cav
    if warnings:
        out += [""] + [f"WARNING: {w}" for w in warnings]
    return "\n".join(out)


def _call_key(name: str, arguments: str) -> str:
    try:
        return name + json.dumps(json.loads(arguments), sort_keys=True)
    except (TypeError, ValueError):
        return name + str(arguments)


# --------------------------------------------------------------------------
# The loop
# --------------------------------------------------------------------------
def run_turn(session: Session, llm: LLMClient, user_text: str,
             config: Optional[LoopConfig] = None) -> TurnResult:
    config = config or LoopConfig()
    registry = session.registry
    messages = build_messages(session, user_text, config)
    session.sources.append(user_text)
    registry.ctx.context = dict(session.frame)
    registry.ctx.user_texts = [t.user for t in session.turns] + [user_text]
    nudges = 0
    trace: List[dict] = []
    scope_codes = scope.detect(user_text)
    if scope_codes:
        trace.append({"event": "scope_flags", "codes": scope_codes})
        messages.append({"role": "system", "content": scope.notice(scope_codes)})
    candidates: Dict[str, tuple] = {}     # rid -> (frame, sources) from this turn's successful analyses
    successes: Dict[str, str] = {}        # identical-call key -> result_id of the first success
    repeats: Counter = Counter()          # identical successful calls attempted again
    turn_rids: List[str] = []
    # Grounding sources from FAILED tool calls: only the structured "computed" field that Python
    # attaches to its own diagnostics (AnalysisError.computed). Error messages, hints and details are
    # never sources: they can quote model input - including the unverified numbers a
    # GROUNDING_FAILED rejection lists - which would let a resent wrong number "verify" itself.
    turn_computed: List[str] = []
    tool_failures: Counter = Counter()
    identical_failures: Counter = Counter()
    errors = 0
    revisions = 0

    def finish(kind: str, text: str, output: str, rids: List[str], warnings: List[str],
               history_text: str) -> TurnResult:
        session.turns.append(Turn(user_text, kind, history_text, rids))
        session.last_trace = trace
        return TurnResult(kind, text, output, rids, warnings, trace)

    def partial(reason: str) -> TurnResult:
        trace.append({"event": "stop", "reason": reason})
        lines = [f"I could not complete this request: {reason}",
                 "No figures are reported beyond the results below, which Python computed before the stop."
                 if turn_rids else "No figures are reported because none were computed."]
        body = lines + ([""] + [render_result(session, r) for r in turn_rids] if turn_rids else [])
        cav = _caveat_lines(session, turn_rids)
        if cav:
            body += ["", "Limitations and caveats:"] + cav
        output = "\n".join(body + _scope_lines(scope_codes))
        hist = lines[0] + (" Completed: " + "; ".join(registry.ctx.results.summary_line(r) for r in turn_rids)
                           if turn_rids else "")
        return finish("partial", lines[0], output, turn_rids, [], hist)

    def check_final(args: dict) -> List[str]:
        """Only unverified NUMBERS block an answer. An invalid citation on its own
        (e.g. citing a tool name after a GATE_FAILED, which has no result_id) is
        dropped and logged: blocking it pushed models into repeating failed calls."""
        invalid = [r for r in args["cited_result_ids"] if r not in registry.ctx.results]
        if invalid:
            trace.append({"event": "dropped_invalid_citations", "ids": invalid})
        prose = " ".join([args["answer"], *args.get("assumptions", []), *args.get("limitations", [])])
        cited = [json.dumps(registry.ctx.results.get(r).observation, ensure_ascii=False)
                 for r in args["cited_result_ids"] if r in registry.ctx.results]
        # Numbers Python computed inside a failed tool call this turn (e.g. "40 rows, 1 distinct
        # price" from a regression gate) are legitimate sources; they just have no result_id to cite.
        bad = unverified_numbers(prose, session.sources + cited + turn_computed)
        return [f"numbers not found in the cited results (or user input): {bad}"] if bad else []

    def accept_final(args: dict, problems: List[str]) -> TurnResult:
        rids = [r for r in args["cited_result_ids"] if r in registry.ctx.results] or turn_rids
        warnings = [f"Could not verify: {'; '.join(problems)}"] if problems else []
        output = render_answer(session, args, rids, warnings, scope_codes)
        hist = args["answer"] + (" [Results: " + "; ".join(registry.ctx.results.summary_line(r) for r in rids) + "]"
                                 if rids else "")
        if problems:
            # Not a normal answer: labelled on screen and in what the model sees next turn,
            # and it does NOT confirm any analysis context.
            output = ("NOT VERIFIED: this answer contains numbers that do not appear in the computed results "
                      f"({'; '.join(problems)}). Rely only on the Python results below.\n\n" + output)
            hist = "[UNVERIFIED answer - its unmatched numbers must not be reused] " + hist
            trace.append({"event": "answer_unverified", "problems": problems})
            return finish("unverified", args["answer"], output, rids, warnings, hist)
        cited_analyses = [r for r in rids if r in candidates]
        chosen = cited_analyses[-1] if cited_analyses else (list(candidates)[-1] if candidates else None)
        if chosen:
            session.frame, srcs = candidates[chosen]
            session.frame_meta = {"turn": len(session.turns) + 1, "sources": srcs}
            trace.append({"event": "context_confirmed", "result_id": chosen})
        return finish("answer", args["answer"], output, rids, warnings, hist)

    for step in range(1, config.max_steps + 1):
        try:
            msg = llm.complete(messages, registry.schemas())
        except LLMError as exc:
            trace.append({"step": step, "event": "llm_error", "error": str(exc)})
            return partial(f"the language model service failed ({exc}).")

        # ---- plain text instead of a tool call ---------------------------
        if not msg.tool_calls:
            if msg.finish_reason == "length":
                errors += 1
                trace.append({"step": step, "event": "truncated_reply"})
                messages.append(msg.to_message())
                messages.append({"role": "system", "content": "Your reply was cut off. Respond with a tool call."})
            elif nudges < config.text_nudges:
                # Plain text skips citations and Python's tables: ask once for the proper tool.
                nudges += 1
                trace.append({"step": step, "event": "text_nudged"})
                messages.append(msg.to_message())
                messages.append({"role": "system", "content":
                                 "Do not reply in plain text. Call final_answer (with cited_result_ids for any "
                                 "numbers) or, if you need information from the user, call ask_clarification."})
            else:
                args = {"answer": msg.content or "", "cited_result_ids": [], "assumptions": [], "limitations": []}
                problems = check_final(args)
                trace.append({"step": step, "event": "text_as_final", "problems": problems})
                if not problems or revisions >= config.grounding_revisions:
                    return accept_final(args, problems)
                revisions += 1
                messages.append(msg.to_message())
                messages.append({"role": "system", "content": f"{GROUNDING_FAILED}: {'; '.join(problems)}. "
                                 "Use only numbers from tool results (call a tool if needed), then call final_answer."})
            if errors >= config.max_errors_per_turn:
                return partial(f"too many errors in one turn ({errors}).")
            continue

        # ---- tool calls ----------------------------------------------------
        messages.append(msg.to_message())
        terminal: Optional[TurnResult] = None
        for tc in msg.tool_calls:
            entry: Dict[str, Any] = {"step": step, "tool": tc.name, "arguments": tc.arguments}
            if tc.name in ("ask_clarification", "final_answer"):
                args, err = registry.parse(tc.name, tc.arguments)
                if err:
                    obs = err
                    errors += 1
                elif tc.name == "ask_clarification" and scope_codes:
                    obs = error(UNSUPPORTED_REQUEST,
                                "This question asks about something the data cannot show: "
                                + " ".join(scope.statement(c) for c in scope_codes),
                                hint="Do not ask the user to choose a stand-in measure. Call final_answer saying "
                                     "what is missing and what data would be needed.")
                    errors += 1
                elif tc.name == "ask_clarification":
                    obs = {"ok": True}
                    q = args["question"] + (f" Options: {', '.join(args['options'])}" if args.get("options") else "")
                    terminal = terminal or finish("clarification", q, q, [], [], q)
                else:
                    problems = check_final(args)
                    entry["grounding_problems"] = problems
                    if problems and revisions < config.grounding_revisions:
                        revisions += 1
                        obs = error(GROUNDING_FAILED, "; ".join(problems),
                                    hint="Quote only numbers that appear in tool results and cite their result_ids. "
                                         "Remove or correct the unverified numbers, then call final_answer again. "
                                         "Do not repeat a tool call that already failed.")
                    else:
                        obs = {"ok": not problems, "status": "unverified" if problems else "verified"}
                        terminal = terminal or accept_final(args, problems)
            elif _call_key(tc.name, tc.arguments) in successes:
                # Same tool + same arguments as a call that already succeeded this turn:
                # re-running it cannot make progress (H11 asked for the same total 10 times).
                # v7: return the stored observation instead of an error. In v6 an error here stopped turns
                # the old agent finished after a harmless re-check (held-out v2, V04).
                key = _call_key(tc.name, tc.arguments)
                repeats[key] += 1
                rid = successes[key]
                obs = dict(registry.ctx.results.get(rid).observation)
                obs.update(ok=True, result_id=rid, repeat_of=rid,
                           note=f"Repeated call: identical to {rid}, which already succeeded; the result cannot change. "
                                "Use it, call a different tool, or call final_answer. If the tools cannot compute what "
                                "the user asked, say so in final_answer instead of retrying.")
                entry["repeat_of"] = rid
            else:
                obs, args = registry.dispatch(tc.name, tc.arguments)
                if obs["ok"]:
                    rid = obs["result_id"]
                    turn_rids.append(rid)
                    successes[_call_key(tc.name, tc.arguments)] = rid
                    if tc.name in ANALYSIS_TOOLS:
                        candidates[rid] = _frame_from(tc.name, args, rid)
                else:
                    errors += 1
                    identical_failures[(tc.name, json.dumps(args, sort_keys=True) if args else tc.arguments)] += 1
                    if obs["error_code"] == TOOL_FAILURE:
                        tool_failures[tc.name] += 1
            content = json.dumps(obs, ensure_ascii=False)
            if (not obs.get("ok") and tc.name not in ("final_answer", "ask_clarification")
                    and isinstance(obs.get("computed"), dict)):
                turn_computed.append(json.dumps(obs["computed"], ensure_ascii=False))
            entry.update(ok=obs.get("ok"), error_code=obs.get("error_code"), result_id=obs.get("result_id"))
            trace.append(entry)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": content})

        if terminal:
            return terminal
        for name, n in tool_failures.items():
            if n >= config.max_tool_failures:
                return partial(f"tool {name!r} failed {n} times (retry limit {config.max_tool_failures}).")
        if any(n >= config.max_identical_failures for n in identical_failures.values()):
            return partial("the same failing tool call was repeated.")
        if any(n >= config.max_identical_successes for n in repeats.values()):
            return partial("no progress: the same tool call was repeated with the same result. "
                           "The available tools may not support this request.")
        if errors >= config.max_errors_per_turn:
            return partial(f"too many errors in one turn ({errors}).")

    return partial(f"step limit reached ({config.max_steps} model calls) without a final answer.")
