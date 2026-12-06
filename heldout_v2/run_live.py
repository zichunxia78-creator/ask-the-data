"""Run frozen questions live through the OLD (comparison/v5, pre-HITL-fix) or NEW (agent/) agent.

    .venv/bin/python heldout_v2/run_live.py --agent new --questions heldout_v2/questions.json --reps 3 --out heldout_v2/runs/new
    .venv/bin/python heldout_v2/run_live.py --agent old --questions heldout_v2/questions.json --reps 3 --out heldout_v2/runs/old
    .venv/bin/python heldout_v2/run_live.py --agent new --questions heldout/questions.json --ids H11 H12 H16 --out heldout_v2/runs/regression_h

Each conversation runs in its own process (comparison/run_prompt.py) with a fresh session.
Output: results.json (full traces, usage, agent hash) and answers.md (for grading).
"""
import argparse, concurrent.futures as cf, json, os, subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENTS = {"new": str(ROOT), "old": str(ROOT / "comparison/v5"), "v5": str(ROOT / "comparison/v5"),
          "v6": str(ROOT / "comparison/v6")}


def run(agent, model, turns):
    cmd = [str(ROOT / ".venv/bin/python"), str(ROOT / "comparison/run_prompt.py"), "--model", model]
    for t in turns:
        cmd += ["--turn", t]
    p = subprocess.run(cmd, cwd=str(ROOT), env={**os.environ, "PYTHONPATH": AGENTS[agent]},
                       capture_output=True, text=True, timeout=900)
    return {"error": p.stderr[-1500:]} if p.returncode else json.loads(p.stdout.strip().splitlines()[-1])


def chain(t):
    out = []
    for s in t["steps"]:
        if "tool" in s:
            out.append(s["tool"] + (f" ✗{s['error_code']}" if s.get("error_code") else ""))
        elif s.get("event") not in ("context_confirmed",):
            out.append(f"[{s.get('event')}]")
    return " → ".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", choices=AGENTS, required=True)
    ap.add_argument("--questions", required=True)
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--model", default="gpt-4.1")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    qs = [q for q in json.loads(Path(a.questions).read_text()) if not a.ids or q["id"] in a.ids]
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    jobs = [(q, r) for q in qs for r in range(1, a.reps + 1)]
    res = {}
    with cf.ThreadPoolExecutor(a.workers) as pool:
        futs = {pool.submit(run, a.agent, a.model, q["turns"]): (q["id"], r) for q, r in jobs}
        for f in cf.as_completed(futs):
            res[futs[f]] = f.result()
            d = res[futs[f]]
            kinds = "ERROR" if "error" in d else "/".join(t["kind"] for t in d["turns"])
            print(f"[{len(res)}/{len(jobs)}] {a.agent} {futs[f][0]} run {futs[f][1]}: {kinds}", flush=True)
    hashes = {d.get("agent_sha256_16") for d in res.values() if "error" not in d}
    (out / "results.json").write_text(json.dumps(
        {"agent": a.agent, "agent_sha256_16": sorted(hashes), "model": a.model, "questions_file": a.questions,
         "runs": {f"{k[0]}|{k[1]}": v for k, v in sorted(res.items())}}, ensure_ascii=False, indent=1))
    lines = [f"# {a.agent.upper()} agent ({', '.join(sorted(hashes))}), {a.model}, {a.reps} runs each", ""]
    for q in qs:
        lines += [f"## {q['id']} ({q['trap']})", f"**Pass if:** {q['pass_if']}", ""]
        for r in range(1, a.reps + 1):
            d = res[(q["id"], r)]
            if "error" in d:
                lines += [f"**Run {r}:** ERROR {d['error'][-400:]}", ""]
                continue
            for i, t in enumerate(d["turns"], 1):
                tag = f"Run {r}" + (f" turn {i}" if len(d["turns"]) > 1 else "")
                lines += [f"**{tag}** — `{t['kind']}` — `{chain(t)}`" + (" ⚠ warning" if t["warnings"] else ""),
                          "> " + (t["text"] or "").strip().replace("\n", " "), ""]
        lines += ["**Grade:** ____", ""]
    (out / "answers.md").write_text("\n".join(lines))
    print("wrote", out)


if __name__ == "__main__":
    main()
