"""LLM clients. The loop depends only on ``LLMClient.complete``.

OpenAIClient: Chat Completions with native tool calling. We disable the
SDK's own retries (max_retries=0) so the retry policy is ours and visible.
No agent framework or SDK tool runner is used.

FakeLLM: scripted responses for deterministic tests; records every request.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional, Protocol, Sequence, Union

DEFAULT_MODEL = os.environ.get("ASK_DATA_MODEL", "gpt-4.1-mini")


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON text, exactly as the model produced it


@dataclass
class AssistantMessage:
    content: Optional[str]
    tool_calls: List[ToolCall] = field(default_factory=list)
    finish_reason: str = "stop"

    def to_message(self) -> dict:
        m: dict = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            m["tool_calls"] = [{"id": c.id, "type": "function",
                                "function": {"name": c.name, "arguments": c.arguments}}
                               for c in self.tool_calls]
        return m


class LLMError(Exception):
    """The model service could not produce a response after our retries."""


class LLMClient(Protocol):
    def complete(self, messages: List[dict], tools: List[dict]) -> AssistantMessage: ...


def redact(obj: Any) -> Any:
    """Defensive scrub of anything that looks like an API key."""
    text = json.dumps(obj, ensure_ascii=False)
    text = re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "sk-[REDACTED]", text)
    return json.loads(text)


def build_payload(model: str, temperature: float, messages: List[dict], tools: List[dict]) -> dict:
    """The exact request body sent to POST /v1/chat/completions."""
    return {"model": model, "messages": messages, "tools": tools,
            "tool_choice": "auto", "parallel_tool_calls": False, "temperature": temperature}


class OpenAIClient:
    def __init__(self, model: str = DEFAULT_MODEL, temperature: float = 0.0,
                 max_api_retries: int = 2, backoff_seconds: float = 1.0, timeout: float = 60.0,
                 on_request: Optional[Callable[[dict], None]] = None):
        import openai  # imported lazily so tests never need the package configured

        self._openai = openai
        self._client = openai.OpenAI(max_retries=0, timeout=timeout)  # reads OPENAI_API_KEY
        self.model = model
        self.temperature = temperature
        self.max_api_retries = max_api_retries
        self.backoff_seconds = backoff_seconds
        self.on_request = on_request
        self.usage = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0}

    def complete(self, messages: List[dict], tools: List[dict]) -> AssistantMessage:
        payload = build_payload(self.model, self.temperature, messages, tools)
        if self.on_request:
            self.on_request(payload)
        o = self._openai
        transient = (o.APIConnectionError, o.APITimeoutError, o.RateLimitError, o.InternalServerError)
        last: Optional[Exception] = None
        for attempt in range(self.max_api_retries + 1):
            try:
                resp = self._client.chat.completions.create(**payload)
                break
            except transient as exc:
                last = exc
                if attempt < self.max_api_retries:
                    time.sleep(self.backoff_seconds * 2 ** attempt)
            except o.OpenAIError as exc:  # auth, bad request, ...: retrying will not help
                raise LLMError(f"{type(exc).__name__}: {exc}") from None
        else:
            raise LLMError(f"{type(last).__name__} after {self.max_api_retries + 1} attempts: {last}")
        self.usage["requests"] += 1
        if getattr(resp, "usage", None):
            self.usage["prompt_tokens"] += resp.usage.prompt_tokens or 0
            self.usage["completion_tokens"] += resp.usage.completion_tokens or 0
        choice = resp.choices[0]
        msg = choice.message
        calls = [ToolCall(c.id, c.function.name, c.function.arguments) for c in (msg.tool_calls or [])]
        content = msg.content if msg.content is not None else getattr(msg, "refusal", None)
        return AssistantMessage(content, calls, choice.finish_reason or "stop")


# --------------------------------------------------------------------------
# Fake LLM for deterministic tests
# --------------------------------------------------------------------------
Step = Union[AssistantMessage, Exception, Callable[[List[dict]], Union[AssistantMessage, Exception]]]


def call(name: str, **arguments: Any) -> AssistantMessage:
    """Shorthand: an assistant message that makes one tool call."""
    return calls((name, arguments))


def calls(*pairs: Any) -> AssistantMessage:
    return AssistantMessage(None, [ToolCall(f"call_{i}", n, a if isinstance(a, str) else json.dumps(a))
                                   for i, (n, a) in enumerate(pairs)], "tool_calls")


def text(content: str, finish_reason: str = "stop") -> AssistantMessage:
    return AssistantMessage(content, [], finish_reason)


class FakeLLM:
    """Plays a fixed script. Each step is a message, an exception to raise,
    or a function of the messages so far (to react to tool results)."""

    def __init__(self, script: Sequence[Step], repeat_last: bool = False):
        self.script = list(script)
        self.repeat_last = repeat_last
        self.requests: List[dict] = []

    def complete(self, messages: List[dict], tools: List[dict]) -> AssistantMessage:
        self.requests.append(json.loads(json.dumps({"messages": messages, "tools": tools})))
        i = len(self.requests) - 1
        if i >= len(self.script):
            if not (self.repeat_last and self.script):
                raise AssertionError(f"FakeLLM script exhausted at request {i + 1}")
            i = len(self.script) - 1
        step = self.script[i]
        if callable(step) and not isinstance(step, AssistantMessage):
            step = step(messages)
        if isinstance(step, Exception):
            raise step
        return step
