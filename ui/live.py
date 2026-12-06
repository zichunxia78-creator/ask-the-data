"""Live mode ("Try the agent") for the replay server.

Thin wrapper around the EXISTING agent: each browser conversation gets its own
agent.loop.Session (own ToolContext, own result IDs R1, R2 ..., own confirmed
context), and every message goes through agent.loop.run_turn. No second loop.

- The OpenAI key is read from the server's environment / .env by the OpenAI
  client. It is never put in a response; error messages are scrubbed.
- One turn at a time per conversation: a second message while a turn is
  running gets HTTP 409 (busy).
- Every turn is saved to live_runs/<YYYY-MM-DD>/<session_id>.json in the same
  shape as the held-out run records, so it appears in Review runs as
  "Live sessions". Live questions have no answer key: they are never graded
  and no accuracy is computed.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
LIVE_DIR = ROOT / "live_runs"

_KEY_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{4,}|Bearer\s+[A-Za-z0-9_\-\.]+)")


def scrub(text: str) -> str:
    """Remove anything that looks like an API key or bearer token."""
    return _KEY_RE.sub("[REDACTED]", str(text))


def agent_hash() -> str:
    d = ROOT / "agent"
    return hashlib.sha256(b"".join(p.read_bytes() for p in sorted(d.glob("*.py")))).hexdigest()[:16]


class Busy(Exception):
    pass


class LLMUnavailable(Exception):
    pass


@dataclass
class LiveConversation:
    id: str
    session: object                    # agent.loop.Session
    llm: object
    started_at: str
    lock: threading.Lock = field(default_factory=threading.Lock)
    turns: List[dict] = field(default_factory=list)
    verifications: List[dict] = field(default_factory=list)   # one per turn, saved in a SEPARATE file
    path: Optional[Path] = None
    observer: object = None            # ui.agent_status.Observer: what the status panel shows


class LiveManager:
    """Holds the live conversations. `llm_factory` is injectable so tests use FakeLLM."""

    def __init__(self, llm_factory: Optional[Callable[[], object]] = None, model: Optional[str] = None,
                 out_dir: Path = LIVE_DIR, dataset_loader: Optional[Callable[[], object]] = None,
                 verify_df=None):
        import os
        # gpt-4.1 is the project's settled model; agent.llm's import-time default may be stale
        self.model = model or os.environ.get("ASK_DATA_MODEL") or "gpt-4.1"
        self.out_dir = Path(out_dir)
        self._factory = llm_factory
        self._loader = dataset_loader
        self._ds = None
        self._ds_lock = threading.Lock()
        self.conversations: Dict[str, LiveConversation] = {}
        self._agent_hash = agent_hash()
        self.on_saved: Optional[Callable[[dict], None]] = None   # server hook: refresh Review runs
        self._verify_df = verify_df          # tests may pass a frame; None = verifier reads the prepared CSV itself

    # ---- setup -------------------------------------------------------------
    def status(self) -> dict:
        import os
        ready = self._factory is not None or bool(os.environ.get("OPENAI_API_KEY"))
        return {"llm_ready": ready, "model": self.model, "agent_sha256_16": self._agent_hash,
                "data_view": "prepared", "records_dir": str(self.out_dir.relative_to(ROOT))
                if self.out_dir.is_relative_to(ROOT) else str(self.out_dir)}

    def _dataset(self):
        with self._ds_lock:                 # load the CSV once; tools only read it
            if self._ds is None:
                if self._loader:
                    self._ds = self._loader()
                else:
                    from agent.data import load_view
                    self._ds = load_view("prepared")
            return self._ds

    def _llm(self):
        if self._factory is not None:
            return self._factory()
        try:
            from agent.llm import OpenAIClient
            return OpenAIClient(model=self.model)      # reads OPENAI_API_KEY on the server
        except Exception as exc:
            raise LLMUnavailable(scrub(f"Cannot start the LLM client: {exc}. "
                                       "Set OPENAI_API_KEY in .env on the server and restart.")) from None

    # ---- conversations -------------------------------------------------------
    def new_conversation(self) -> LiveConversation:
        from agent.loop import Session
        from agent.tools import ToolContext, ToolRegistry
        from agent.loop import LoopConfig
        from ui.agent_status import ObservedLLM, Observer, observe_registry
        observer = Observer(LoopConfig().max_steps)
        llm = ObservedLLM(self._llm(), observer)
        session = Session(ToolRegistry(ToolContext(self._dataset())))
        observe_registry(session.registry, observer)
        now = dt.datetime.now()
        cid = now.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        conv = LiveConversation(cid, session, llm, now.isoformat(timespec="seconds"), observer=observer)
        conv.path = self.out_dir / now.strftime("%Y-%m-%d") / f"{cid}.json"
        self.conversations[cid] = conv
        return conv

    def get(self, cid: str) -> LiveConversation:
        if cid not in self.conversations:
            raise KeyError(cid)
        return self.conversations[cid]

    def ask(self, cid: str, message: str) -> dict:
        from agent.llm import LLMError
        from agent.loop import LoopConfig, run_turn
        conv = self.get(cid)
        if not conv.lock.acquire(blocking=False):
            raise Busy(cid)
        conv.observer.begin()
        try:
            s = conv.session
            t0 = dt.datetime.now()
            try:
                r = run_turn(s, conv.llm, message, LoopConfig())
                # run_turn reports LLM failures as a partial answer whose text quotes the API error;
                # scrub everything shown or saved in case an error message echoes a key
                turn = {"user": message, "kind": r.kind, "text": scrub(r.text or ""), "output": scrub(r.output or ""),
                        "warnings": [scrub(w) for w in r.warnings], "steps": r.trace, "result_ids": r.result_ids,
                        "confirmed_context": dict(s.frame), "context_meta": dict(s.frame_meta)}
            except LLMError as exc:
                # run_turn raised before finishing: nothing was answered or committed as context
                turn = {"user": message, "kind": "error", "text": None, "output": None, "warnings": [],
                        "steps": list(s.last_trace or []), "result_ids": [],
                        "error": scrub(f"LLM error: {exc}"),
                        "confirmed_context": dict(s.frame), "context_meta": dict(s.frame_meta)}
            # the trace can quote API errors too: scrub the whole turn before it is saved or returned
            turn = json.loads(scrub(json.dumps(turn, ensure_ascii=False, default=str)))
            turn["started_at"] = t0.isoformat(timespec="seconds")
            turn["seconds"] = round((dt.datetime.now() - t0).total_seconds(), 1)
            conv.turns.append(turn)
            record = self.save(conv)
            verification = self.verify(conv, len(conv.turns) - 1, record)
            return {"conversation_id": cid, "turn_index": len(conv.turns) - 1, "turn": turn,
                    "verification": verification,
                    "results": self.results_for(conv, turn["result_ids"]),
                    "usage": record["usage"], "review_run_id": record_run_id(conv.path)}
        finally:
            conv.observer.end()
            conv.lock.release()

    def state(self, cid: str) -> dict:
        """The status panel: built from real tool calls and results, never from the model's narration."""
        from ui.agent_status import OUTCOME_TEXT, memory_text
        conv = self.get(cid)
        snap = conv.observer.snapshot()
        s = conv.session
        last = conv.turns[-1] if conv.turns else None
        ver = conv.verifications[-1] if conv.verifications and not snap["running"] else None
        counts = {}
        if ver:
            for c in ver.get("checks", []):
                counts[c["status"]] = counts.get(c["status"], 0) + 1
        frame, meta = dict(s.frame), dict(s.frame_meta)
        if last is None:
            mem_note = "Nothing yet. Context is saved only after a verified answer."
        elif last["kind"] == "answer" and frame:
            mem_note = "Follow-ups like \"what about Q2?\" will reuse this."
        elif frame:
            mem_note = "Last answer was not verified, so it was not saved; this is from an earlier answer."
        else:
            mem_note = "Nothing saved: no verified answer yet."
        return scrub_obj({
            "conversation_id": cid, "turns": len(conv.turns), **snap,
            "outcome": None if snap["running"] or not last else
                {"kind": last["kind"], "label": OUTCOME_TEXT.get(last["kind"], last["kind"]),
                 "result_ids": last.get("result_ids", [])},
            "memory": {"fields": memory_text(frame, meta), "from_turn": meta.get("turn"), "note": mem_note},
            "verification": counts or None,
        })

    # ---- results and records ---------------------------------------------------
    def results_for(self, conv: LiveConversation, rids: List[str]) -> List[dict]:
        from agent.loop import render_result
        from ui.agent_status import result_view
        out = []
        for rid in rids:
            r = conv.session.registry.ctx.results.get(rid)
            out.append({"result_id": rid, "tool": r.tool, "args": r.args,
                        "rendered": render_result(conv.session, rid),
                        "caveats": r.observation.get("caveats", []),
                        "notes": r.observation.get("notes"),
                        "view": result_view(r.tool, r.args or {}, r.observation)})
        return out

    def record(self, conv: LiveConversation) -> dict:
        results = {r.result_id: {"tool": r.tool, "args": r.args, "observation": r.observation}
                   for r in conv.session.registry.ctx.results}
        usage = dict(getattr(conv.llm, "usage", {}) or {})
        return {"kind": "live_session", "conversation_id": conv.id, "started_at": conv.started_at,
                "model": getattr(conv.llm, "model", self.model), "agent_sha256_16": self._agent_hash,
                "data_view": conv.session.registry.ctx.ds.view, "answer_key": None,
                "graded": False, "usage": usage, "turns": conv.turns, "results": results}

    def verify(self, conv: LiveConversation, idx: int, record: dict) -> dict:
        """Check the finished turn; the turn itself is never modified. Saved next to the
        conversation record as <id>.verification.json."""
        from ui.verify import NOT_CHECKED, VERIFIER, verify_turn
        try:
            v = verify_turn(conv.turns[idx], record["results"], [t["user"] for t in conv.turns[:idx + 1]],
                            data_view=record["data_view"], df=self._verify_df)
        except Exception as exc:                       # a verifier bug must not break the conversation
            v = {"verifier": VERIFIER, "coverage": "error", "error": scrub(f"{type(exc).__name__}: {exc}"),
                 "checks": [{"id": "verifier", "group": "Verifier", "name": "Verifier", "status": NOT_CHECKED,
                             "method": "-", "reason": "The verifier failed on this turn, so nothing was checked.",
                             "evidence": None}]}
        v["turn_index"] = idx
        conv.verifications.append(v)
        vp = verification_path(conv.path)
        tmp = vp.with_suffix(".tmp")
        tmp.write_text(json.dumps({"conversation_id": conv.id, "note": "Answer verification, kept separate from the "
                                   "conversation record; the agent's answers are not modified.",
                                   "turns": conv.verifications}, ensure_ascii=False, indent=1, default=str))
        tmp.replace(vp)
        if self.on_saved:
            self.on_saved(record | {"_path": str(conv.path)})
        return v

    def save(self, conv: LiveConversation) -> dict:
        rec = self.record(conv)
        conv.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = conv.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1, default=str))
        tmp.replace(conv.path)                       # whole file replaced atomically after each turn
        if self.on_saved:
            self.on_saved(rec | {"_path": str(conv.path)})
        return rec


def scrub_obj(obj):
    return json.loads(scrub(json.dumps(obj, ensure_ascii=False, default=str)))


def verification_path(path: Path) -> Path:
    return path.with_name(path.stem + ".verification.json")


def record_run_id(path: Path) -> str:
    return f"live|{path.stem}"
