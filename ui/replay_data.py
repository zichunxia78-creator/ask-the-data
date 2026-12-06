"""Load EXISTING evaluation records into one shape for the replay interface.

Read-only: no API calls and no agent code. It never computes an accuracy
score; every grade is shown per run, with who graded it and how.

Sources (all already on disk):
  tuning set   eval_runs/full-20261203-v5, -v6  results.jsonl   graded by scripts/run_eval.py (automatic)
  held-out v1  heldout/                          results + ai_grades.json (AI: Claude)
  held-out v2  heldout_v2/runs/{v2_old,v2_new,regression_H_new}  + ai_grades.json (AI: Claude)
  live         live_runs/<date>/<id>.json  saved by Try the agent; no answer key, never graded
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
NOT_CHECKED = "not_checked"

# scripts/run_eval.py checks that compare numbers with the course-supplied key
# evaluation/reference_results.json; every other check is a regex/heuristic on the prose or trace.
KEY_CHECKS = {"quarterly_dollars_match", "quarterly_bottles_match", "top10_counties_match",
              "share_computed_correctly", "q2_top5_match", "regression_matches_key"}

TUNING_RUNS = [("full-20261203-v5", "v5 (before HITL fixes)"), ("full-20261203-v6", "v6 (HITL fixes)")]


def _jsonl(p: Path) -> List[dict]:
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]


def _step(s: dict) -> dict:
    if "tool" in s:
        return {"step": s.get("step"), "tool": s["tool"], "arguments": s.get("arguments"), "ok": s.get("ok", s.get("error_code") is None),
                "error_code": s.get("error_code"), "result_id": s.get("result_id"), "repeat_of": s.get("repeat_of"),
                "grounding_problems": s.get("grounding_problems")}
    return {"step": s.get("step"), "event": s.get("event"), "detail": {k: v for k, v in s.items() if k not in ("event", "step")}}


def _key_for(qid: str, key: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in key.items() if k.split("_", 1)[0] == qid}


def load_tuning() -> List[dict]:
    if not (ROOT / "evaluation/requests.jsonl").exists():
        return []                         # course-supplied cases are not in every copy of this repo
    cases = {c["id"]: c for c in _jsonl(ROOT / "evaluation/requests.jsonl")}
    out = []
    for folder, agent in TUNING_RUNS:
        f = ROOT / "eval_runs" / folder / "results.jsonl"
        if not f.exists():
            continue
        for r in _jsonl(f):
            c = cases[r["case"]]
            users = [h["content"] for h in c.get("conversation_history", []) if h.get("role") == "user"] + [c["request"]]
            checks = [{"name": k, "passed": v,
                       "method": ("numeric comparison with evaluation/reference_results.json (course-supplied key)"
                                  if k in KEY_CHECKS else "regex / heuristic on answer text or tool trace")}
                      for k, v in r["checks"].items()]
            keyed = [c_ for c_ in checks if c_["name"] in KEY_CHECKS]
            failed = [c_["name"] for c_ in checks if not c_["passed"]]
            out.append({
                "id": f"tuning|{folder}|{r['case']}|{r['rep']}",
                "set": "Tuning set (course-supplied cases)", "run_folder": f"eval_runs/{folder}",
                "agent": agent, "model": r["model"], "case": r["case"], "rep": r["rep"],
                "question": {"turns": users, "trap": c.get("origin", ""),
                             "expected": c.get("expected_behavior", ""),
                             "question_source": "course-supplied (evaluation/requests.jsonl)"},
                "answer_key": ({"status": "checked", "source": "evaluation/reference_results.json (course-supplied)",
                                "by": "automatic scorer", "checks": [c_["name"] for c_ in keyed]}
                               if keyed else {"status": NOT_CHECKED, "source": None,
                                              "note": "no independent answer-key check for this case"}),
                "turns": [{"user": " / ".join(users), "kind": r["kind"], "prior_kinds": r.get("prior_kinds", []),
                           "text": r.get("answer"), "output": r.get("output"), "warnings": r.get("warnings", []),
                           "steps": [_step(s) for s in r.get("tool_calls", [])]}],
                "grades": [{"grader": "automatic scorer (scripts/run_eval.py)", "outcome": "pass" if r["passed"] else "fail",
                            "reason": ("all checks passed" if not failed else "failed checks: " + ", ".join(failed)),
                            "checks": checks}],
                "usage": r.get("usage"),
            })
    return out


def _heldout(label: str, folder: str, qfile: Path, keyfile: Path, results: dict, grades: Dict[str, dict],
             grader: str, agent: str, qsource: str) -> List[dict]:
    qs = {q["id"]: q for q in json.loads(qfile.read_text())}
    key = json.loads(keyfile.read_text()) if keyfile.exists() else {}
    out = []
    for k, run in results["runs"].items():
        qid, rep = k.split("|")
        q = qs[qid]
        g = grades.get(qid, {}).get(rep)
        qkey = _key_for(qid, key)
        out.append({
            "id": f"{folder}|{qid}|{rep}", "set": label, "run_folder": folder,
            "agent": agent + (f" [{run.get('agent_sha256_16')}]" if run.get("agent_sha256_16") else ""),
            "model": results.get("model", "gpt-4.1"), "case": qid, "rep": int(rep),
            "question": {"turns": q["turns"], "trap": q["trap"], "expected": q["pass_if"], "question_source": qsource},
            "answer_key": ({"status": "available", "source": str(keyfile.relative_to(ROOT)) + " (plain pandas; written by Claude)",
                            "by": "AI grader compared answers with these values", "values": qkey}
                           if qkey else {"status": NOT_CHECKED, "source": None,
                                         "note": "no independent answer key for this question (behaviour only)"}),
            "turns": [{"user": t["user"], "kind": t["kind"], "text": t.get("text"), "output": t.get("output"),
                       "warnings": t.get("warnings", []), "steps": [_step(s) for s in t.get("steps", [])],
                       "confirmed_context": t.get("confirmed_context"), "context_meta": t.get("context_meta")}
                      for t in run.get("turns", [])],
            "error": run.get("error"),
            "grades": ([{"grader": grader, "outcome": g["outcome"], "reason": g["reason"], "checks": []}] if g else
                       [{"grader": "none", "outcome": NOT_CHECKED, "reason": "not graded", "checks": []}]),
            "usage": run.get("usage"),
        })
    return out


def load_heldout() -> List[dict]:
    out = []
    if not (ROOT / "heldout/ai_grades.json").exists():
        return out
    g1 = json.loads((ROOT / "heldout/ai_grades.json").read_text())
    out += _heldout("Held-out v1 (now partly regression: H11, H16)", "heldout",
                    ROOT / "heldout/questions.json", ROOT / "heldout/expected_values.json",
                    json.loads((ROOT / "heldout/results_gpt-4.1.json").read_text()), g1["grades"], g1["grader"],
                    "v5", "written by Claude, frozen before the run (heldout/FROZEN.sha256)")
    g2 = json.loads((ROOT / "heldout_v2/ai_grades.json").read_text())
    for sub, agent, gk, qfile, kfile, label in [
        ("v2_old", "v5 (OLD, before HITL fixes)", "old", "heldout_v2/questions.json", "heldout_v2/expected_values.json",
         "Held-out v2 (now regression set)"),
        ("v2_new", "v6 (NEW, HITL fixes)", "new", "heldout_v2/questions.json", "heldout_v2/expected_values.json",
         "Held-out v2 (now regression set)"),
        ("regression_H_new", "v6 (NEW, HITL fixes)", "regression_H_new", "heldout/questions.json",
         "heldout/expected_values.json", "Regression cases H11/H12/H16"),
    ]:
        f = ROOT / "heldout_v2/runs" / sub / "results.json"
        if f.exists():
            out += _heldout(label, f"heldout_v2/runs/{sub}", ROOT / qfile, ROOT / kfile, json.loads(f.read_text()),
                            g2["grades"][gk], g2["grader"], agent, "written by Claude, frozen before the run")
    return out


LIVE_SET = "Live sessions (Try the agent)"


def live_record(rec: dict, path: Path) -> dict:
    """One saved live conversation -> replay shape. Live questions have no expected
    behaviour and no answer key, so they are 'not checked' and ungraded."""
    users = [t["user"] for t in rec.get("turns", [])]
    vf = path.with_name(path.stem + ".verification.json")
    ver = {v.get("turn_index"): v for v in (json.loads(vf.read_text()).get("turns", []) if vf.exists() else [])}
    try:
        folder = str(path.parent.relative_to(ROOT))
    except ValueError:
        folder = str(path.parent)
    return {
        "id": f"live|{path.stem}", "set": LIVE_SET, "run_folder": folder,
        "agent": f"live [{rec.get('agent_sha256_16')}]", "model": rec.get("model"),
        "case": "LIVE-" + path.stem[-6:], "rep": 1, "started_at": rec.get("started_at"),
        "question": {"turns": users or ["(no message yet)"], "trap": "live question",
                     "expected": "None written: this question was typed in Try the agent. "
                                 "There is no expected behaviour and no answer key; judge it from the evidence.",
                     "question_source": "typed by a user in the live interface"},
        "answer_key": {"status": NOT_CHECKED, "source": None,
                       "note": "live question: no independent answer key exists"},
        "turns": [{"user": t["user"], "kind": t["kind"], "text": t.get("text") or t.get("error"),
                   "output": t.get("output") or t.get("error"), "warnings": t.get("warnings", []),
                   "steps": [_step(s) for s in t.get("steps", [])],
                   "confirmed_context": t.get("confirmed_context"), "context_meta": t.get("context_meta"),
                   "verification": ver.get(i)}
                  for i, t in enumerate(rec.get("turns", []))],
        "results": rec.get("results", {}),
        "error": None,
        "grades": [{"grader": "none", "outcome": NOT_CHECKED,
                    "reason": "Live question: not graded automatically or by AI, and no answer key exists. "
                              "Only a human review applies.", "checks": []}],
        "usage": rec.get("usage"),
    }


def load_live(folder: Path = ROOT / "live_runs") -> List[dict]:
    out = []
    for f in sorted(folder.glob("*/*.json")):
        if f.name.endswith(".verification.json"):
            continue
        try:
            out.append(live_record(json.loads(f.read_text()), f))
        except (ValueError, KeyError):
            continue                      # a half-written or foreign file is skipped, never fatal
    return out


def load_all(live_dir: Path = ROOT / "live_runs") -> List[dict]:
    return load_tuning() + load_heldout() + load_live(live_dir)


if __name__ == "__main__":
    recs = load_all()
    import collections
    print(len(recs), "runs")
    print(collections.Counter((r["set"], r["agent"]) for r in recs))
    print(collections.Counter(g["outcome"] for r in recs for g in r["grades"]))
