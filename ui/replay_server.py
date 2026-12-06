"""Evaluation workspace: Review runs (recorded, no API calls) + Try the agent (live).

    .venv/bin/python ui/replay_server.py            # then open http://127.0.0.1:8765
    .venv/bin/python ui/replay_server.py --port 9000 --model gpt-4.1

Review runs: reads evaluation records through ui/replay_data.py. Human reviews
are APPENDED to reviews/human_reviews.jsonl; automatic and AI grades are never modified.

Try the agent: each browser conversation is a separate agent.loop.Session driven
by the existing agent.loop.run_turn (ui/live.py). These calls DO use the OpenAI
API. The key stays in the server process (read from .env / the environment) and is
never sent to the browser. Each conversation is saved under live_runs/ and shows
up in Review runs as "Live sessions", ungraded.

Listens on 127.0.0.1 only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ui.live import Busy, LiveManager, LLMUnavailable, scrub  # noqa: E402
from ui.replay_data import live_record, load_all  # noqa: E402

DECISIONS = {"agree", "disagree", "insufficient_evidence"}
INDEX = Path(__file__).with_name("index.html")
MAX_MESSAGE = 4000


class Handler(BaseHTTPRequestHandler):
    records: dict = {}
    reviews_path: Path = ROOT / "reviews" / "human_reviews.jsonl"
    live: Optional[LiveManager] = None

    # ---- helpers -------------------------------------------------------------
    def _send(self, code: int, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n) or b"{}")

    def read_reviews(self) -> list:
        p = self.reviews_path
        if not p.exists():
            return []
        return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]

    def log_message(self, fmt, *args):  # quiet
        pass

    # ---- GET -----------------------------------------------------------------
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            return self._send(200, INDEX.read_bytes(), "text/html")
        if u.path == "/api/runs":
            reviewed = {r["run_id"] for r in self.read_reviews()}
            return self._send(200, [{"id": r["id"], "set": r["set"], "agent": r["agent"], "case": r["case"], "rep": r["rep"],
                                     "model": r.get("model"), "trap": r["question"]["trap"], "first_turn": r["question"]["turns"][0],
                                     "outcomes": [g["outcome"] for g in r["grades"]],
                                     "graders": [g["grader"] for g in r["grades"]],
                                     "kinds": [t["kind"] for t in r["turns"]],
                                     "answer_key": r["answer_key"]["status"], "human_reviewed": r["id"] in reviewed}
                                    for r in list(self.records.values())])
        if u.path == "/api/run":
            rid = parse_qs(u.query).get("id", [""])[0]
            if rid not in self.records:
                return self._send(404, {"error": "unknown run id"})
            from ui.agent_status import replay_panel
            return self._send(200, {**self.records[rid], "panel": replay_panel(self.records[rid]["turns"]),
                                    "human_reviews": [r for r in self.read_reviews() if r["run_id"] == rid]})
        if u.path == "/api/reviews":
            return self._send(200, self.read_reviews())
        if u.path == "/api/live/status":
            if not self.live:
                return self._send(200, {"enabled": False})
            return self._send(200, {"enabled": True, **self.live.status()})
        if u.path == "/api/live/state":
            if not self.live:
                return self._send(404, {"error": "live mode is disabled on this server"})
            try:
                return self._send(200, self.live.state(parse_qs(u.query).get("id", [""])[0]))
            except KeyError:
                return self._send(404, {"error": "unknown conversation"})
        return self._send(404, {"error": "not found"})

    # ---- POST ----------------------------------------------------------------
    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self._body()
        except ValueError:
            return self._send(400, {"error": "invalid JSON"})
        if path == "/api/review":
            return self._review(body)
        if path == "/api/live/new":
            return self._live_new()
        if path == "/api/live/message":
            return self._live_message(body)
        return self._send(404, {"error": "not found"})

    def _review(self, body: dict):
        rid, decision = body.get("run_id"), body.get("decision")
        reason, reviewer = (body.get("reason") or "").strip(), (body.get("reviewer") or "").strip()
        if rid not in self.records:
            return self._send(400, {"error": "unknown run id"})
        if decision not in DECISIONS:
            return self._send(400, {"error": f"decision must be one of {sorted(DECISIONS)}"})
        if not reason or not reviewer:
            return self._send(400, {"error": "reviewer name and reason are required"})
        rec = self.records[rid]
        g = rec["grades"][0]
        entry = {"run_id": rid, "case": rec["case"], "rep": rec["rep"], "set": rec["set"], "agent": rec["agent"],
                 "reviewed_grade": {"grader": g["grader"], "outcome": g["outcome"], "reason": g["reason"]},
                 "reviewed_turns": len(rec["turns"]),
                 "decision": decision, "reason": reason, "reviewer": reviewer,
                 "evidence": (body.get("evidence") or "").strip() or None,
                 "reviewed_at": dt.datetime.now().isoformat(timespec="seconds"), "review_type": "human"}
        self.reviews_path.parent.mkdir(parents=True, exist_ok=True)
        with self.reviews_path.open("a") as f:           # append-only: earlier reviews are never changed
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return self._send(200, {"ok": True, "saved": entry})

    def _live_new(self):
        if not self.live:
            return self._send(404, {"error": "live mode is disabled on this server"})
        try:
            conv = self.live.new_conversation()
        except LLMUnavailable as exc:
            return self._send(503, {"error": str(exc)})
        except Exception as exc:
            return self._send(500, {"error": scrub(f"{type(exc).__name__}: {exc}")})
        return self._send(200, {"conversation_id": conv.id, **self.live.status()})

    def _live_message(self, body: dict):
        if not self.live:
            return self._send(404, {"error": "live mode is disabled on this server"})
        cid, msg = body.get("conversation_id"), (body.get("message") or "").strip()
        if not msg:
            return self._send(400, {"error": "message is empty"})
        if len(msg) > MAX_MESSAGE:
            return self._send(400, {"error": f"message is longer than {MAX_MESSAGE} characters"})
        try:
            out = self.live.ask(cid, msg)
        except KeyError:
            return self._send(404, {"error": "unknown conversation; start a new one"})
        except Busy:
            return self._send(409, {"error": "this conversation is still running a turn; wait for it to finish"})
        except Exception as exc:                          # never leak a key or a stack trace to the browser
            return self._send(500, {"error": scrub(f"{type(exc).__name__}: {exc}")})
        return self._send(200, out)


def make_server(port: int = 8765, reviews: Optional[Path] = None, live: Optional[LiveManager] = None,
                live_dir: Optional[Path] = None) -> ThreadingHTTPServer:
    """Build a server with its own handler class (so tests can run several side by side)."""
    live_dir = Path(live_dir) if live_dir else (live.out_dir if live else ROOT / "live_runs")
    records = {r["id"]: r for r in load_all(live_dir)}
    H = type("BoundHandler", (Handler,), {"records": records, "live": live,
                                           "reviews_path": Path(reviews).resolve() if reviews else Handler.reviews_path})
    if live:
        def refresh(rec: dict) -> None:                   # a saved live turn appears in Review runs at once
            r = live_record(rec, Path(rec["_path"]))
            records[r["id"]] = r
        live.on_saved = refresh
    return ThreadingHTTPServer(("127.0.0.1", port), H)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--reviews", help="review file (default reviews/human_reviews.jsonl); tests use a scratch file")
    ap.add_argument("--model", help="model for Try the agent (default: ASK_DATA_MODEL or the agent's default)")
    ap.add_argument("--live-dir", help="where live conversations are saved (default live_runs/)")
    ap.add_argument("--no-live", action="store_true", help="Review runs only; no API calls possible")
    a = ap.parse_args()
    live = None
    if not a.no_live:
        import os
        from agent.cli import load_env_file
        load_env_file()                                   # key goes into this process's env only
        live = LiveManager(model=a.model or os.environ.get("ASK_DATA_MODEL"),
                           **({"out_dir": Path(a.live_dir).resolve()} if a.live_dir else {}))
    srv = make_server(a.port, a.reviews, live)
    H = srv.RequestHandlerClass
    print(f"Evaluation workspace: http://127.0.0.1:{a.port}  ({len(H.records)} recorded runs; reviews -> {H.reviews_path})")
    if live:
        st = live.status()
        print(f"Try the agent: model {st['model']}, API key {'found' if st['llm_ready'] else 'NOT found (set OPENAI_API_KEY in .env)'}; "
              f"conversations saved to {st['records_dir']}/")
    else:
        print("Try the agent: disabled (--no-live)")
    srv.serve_forever()


if __name__ == "__main__":
    main()
