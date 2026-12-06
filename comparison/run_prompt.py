"""Run one conversation through whichever `agent` package is on PYTHONPATH and
print a JSON record. Used by side_by_side.py to compare agent versions.

    PYTHONPATH=comparison/v1 .venv/bin/python comparison/run_prompt.py --model gpt-4.1-mini --turn "..."
"""
import argparse
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/constant_price_synthetic.csv"


def load_env():
    env = ROOT / ".env"
    if env.is_file():
        for line in env.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--turn", action="append", required=True)
    ap.add_argument("--fixture", action="store_true")
    a = ap.parse_args()
    load_env()

    import agent
    from agent.data import load_fixture, load_view
    from agent.llm import OpenAIClient
    from agent.loop import LoopConfig, Session, run_turn
    from agent.tools import ToolContext, ToolRegistry

    llm = OpenAIClient(model=a.model, max_api_retries=4, backoff_seconds=2.0)
    session = Session(ToolRegistry(ToolContext(load_fixture(FIXTURE) if a.fixture else load_view("prepared"))))
    turns = []
    for q in a.turn:
        r = run_turn(session, llm, q, LoopConfig())
        turns.append({
            "user": q, "kind": r.kind, "text": r.text, "output": r.output, "warnings": r.warnings,
            # full trace entries: tool, arguments, ok, error_code, result_id, grounding_problems, events
            "steps": r.trace,
            "result_ids": r.result_ids,
            "confirmed_context": dict(session.frame), "context_meta": dict(getattr(session, "frame_meta", {})),
        })
    import hashlib
    agent_dir = Path(agent.__file__).parent
    agent_hash = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(agent_dir.glob("*.py")))).hexdigest()[:16]
    # every stored result (tool, arguments, the observation the model saw) so a reviewer or
    # interface can open R1, R2 ... later; observations are already compact (max 25 table rows)
    results = {r.result_id: {"tool": r.tool, "args": r.args, "observation": r.observation}
               for r in session.registry.ctx.results}
    print(json.dumps({"agent_path": str(agent_dir), "agent_sha256_16": agent_hash, "max_steps": LoopConfig().max_steps,
                      "results": results,
                      "usage": llm.usage, "turns": turns}, ensure_ascii=False))


if __name__ == "__main__":
    main()
