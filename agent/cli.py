"""Terminal interface.

    python -m agent.cli                         # interactive, prepared view
    python -m agent.cli --once "Q2 2025 procurement dollars by quarter?"
    python -m agent.cli --data tests/fixtures/constant_price_synthetic.csv
    python -m agent.cli --log-requests logs/llm_log.jsonl   # redacted payloads

Commands inside the REPL: /context  /trace  /results  /reset  /quit
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def load_env_file(path: Path | None = None) -> None:
    """Load KEY=VALUE lines from a .env file. Existing environment values win."""
    path = path or Path(__file__).resolve().parents[1] / ".env"
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value

from agent.data import load_fixture, load_view
from agent.llm import DEFAULT_MODEL, LLMError, redact
from agent.loop import LoopConfig, Session, render_result, run_turn
from agent.tools import ToolContext, ToolRegistry


def make_request_logger(path: str):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)

    def log(payload: dict) -> None:
        record = {"endpoint": "POST https://api.openai.com/v1/chat/completions",
                  "headers": {"Authorization": "Bearer [REDACTED]"}, "body": redact(payload)}
        with p.open("a") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return log


def build_session(data: str | None, view: str) -> Session:
    ds = load_fixture(data) if data else load_view(view)
    return Session(ToolRegistry(ToolContext(ds)))


def main(argv: list[str] | None = None) -> int:
    load_env_file()
    ap = argparse.ArgumentParser(description="Ask the Data - retail procurement analysis agent")
    ap.add_argument("--view", choices=["prepared", "raw"], default="prepared")
    ap.add_argument("--data", help="Use a synthetic fixture CSV instead of the real data")
    ap.add_argument("--model", default=os.environ.get("ASK_DATA_MODEL", DEFAULT_MODEL))
    ap.add_argument("--once", help="Answer one question and exit")
    ap.add_argument("--log-requests", help="Append redacted LLM request payloads to this JSONL file")
    ap.add_argument("--max-steps", type=int, default=LoopConfig.max_steps)
    a = ap.parse_args(argv)

    from agent.llm import OpenAIClient
    try:
        llm = OpenAIClient(model=a.model, on_request=make_request_logger(a.log_requests) if a.log_requests else None)
    except Exception as exc:  # missing key etc.
        print(f"Cannot start the LLM client: {exc}\nSet OPENAI_API_KEY and retry.", file=sys.stderr)
        return 2
    session = build_session(a.data, a.view)
    config = LoopConfig(max_steps=a.max_steps)
    print(f"Ask the Data - model {a.model}, data: {session.registry.ctx.ds.view} "
          f"({len(session.registry.ctx.ds.df):,} rows). Type /quit to exit.")

    def ask(q: str) -> None:
        try:
            res = run_turn(session, llm, q, config)
        except LLMError as exc:
            print(f"LLM error: {exc}")
            return
        print(f"\n[{res.kind}]\n{res.output}\n")

    if a.once:
        ask(a.once)
        return 0
    while True:
        try:
            q = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not q:
            continue
        if q in ("/quit", "/exit"):
            return 0
        if q == "/context":
            print(json.dumps({"confirmed": session.frame, "confirmed_by": session.frame_meta}, indent=2)
                  if session.frame else "(no confirmed context)")
        elif q == "/trace":
            print(json.dumps(session.last_trace, indent=2))
        elif q == "/results":
            for r in session.registry.ctx.results:
                print(render_result(session, r.result_id))
        elif q == "/reset":
            session.reset()
            print("Conversation context cleared (computed results are kept).")
        else:
            ask(q)


if __name__ == "__main__":
    raise SystemExit(main())
