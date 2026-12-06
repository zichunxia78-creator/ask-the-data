"""Run the frozen held-out questions through the current agent. No code changes are allowed
based on these results (otherwise the set stops being held out).

    .venv/bin/python heldout/run_heldout.py --model gpt-4.1 --reps 3
"""
import argparse, concurrent.futures as cf, hashlib, json, os, subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
H = ROOT / "heldout"


def run(model, turns):
    cmd = [str(ROOT / ".venv/bin/python"), str(ROOT / "comparison/run_prompt.py"), "--model", model]
    for t in turns:
        cmd += ["--turn", t]
    p = subprocess.run(cmd, cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)},
                       capture_output=True, text=True, timeout=600)
    return {"error": p.stderr[-800:]} if p.returncode else json.loads(p.stdout.strip().splitlines()[-1])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gpt-4.1")
    ap.add_argument("--reps", type=int, default=3)
    a = ap.parse_args()
    qs = json.loads((H / "questions.json").read_text())
    agent_hash = hashlib.sha256(b"".join(p.read_bytes() for p in sorted((ROOT / "agent").glob("*.py")))).hexdigest()[:16]
    jobs = [(q, r) for q in qs for r in range(1, a.reps + 1)]
    res = {}
    with cf.ThreadPoolExecutor(6) as pool:
        futs = {pool.submit(run, a.model, q["turns"]): (q["id"], r) for q, r in jobs}
        for f in cf.as_completed(futs):
            res[futs[f]] = f.result()
            print("done", *futs[f], flush=True)
    out = H / f"results_{a.model}.json"
    out.write_text(json.dumps({"model": a.model, "agent_sha256_16": agent_hash,
                               "runs": {f"{k[0]}|{k[1]}": v for k, v in sorted(res.items())}},
                              ensure_ascii=False, indent=1))
    lines = [f"# Held-out answers ({a.model}, {a.reps} runs each, agent {agent_hash})", ""]
    for q in qs:
        lines += [f"## {q['id']} ({q['trap']})", f"**Pass if:** {q['pass_if']}", ""]
        for r in range(1, a.reps + 1):
            d = res[(q["id"], r)]
            if "error" in d:
                lines += [f"**Run {r}:** ERROR {d['error'][:300]}", ""]
                continue
            for i, t in enumerate(d["turns"], 1):
                chain = " → ".join(s["tool"] + (f" ✗{s['error_code']}" if s.get("error_code") else "")
                                   if "tool" in s else f"[{s['event']}]" for s in t["steps"])
                tag = f"Run {r}" + (f" turn {i}" if len(d["turns"]) > 1 else "")
                lines += [f"**{tag}** — `{t['kind']}` — `{chain}`" + (" ⚠ grounding warning" if t["warnings"] else ""),
                          "> " + (t["text"] or "").strip().replace("\n", " "), ""]
        lines += ["**Grade:** ____", ""]
    (H / f"answers_{a.model}.md").write_text("\n".join(lines))
    print("wrote", out)


if __name__ == "__main__":
    main()
