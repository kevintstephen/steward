"""Chat turns traced to Braintrust, one trace per agent turn. Off unless asked for.

    STEWARD_TRACE_TO_BRAINTRUST=1 uv run --with braintrust==0.52.0 --env-file .env \\
        python -m steward.console        # or python -m steward.telegram

The first `Tracer` of a process calls `enable_from_env()` when `STEWARD_TRACE_TO_BRAINTRUST=1`
(see `steward.tracing.sinks`); with `BRAINTRUST_API_KEY` also set, it registers a `TurnSink`. Each
root `invoke_agent` span (one console chat message, so one Telegram text too) becomes a trace in
project `steward-cs329z`: a task span with the user message and the final reply, holding the
model calls (llm spans with tokens and what the model said), the tool calls (arguments and
result) and the mandate and approval spans. Values are cut to `MAX_CHARS`. Task runs traced in
the same process are sent the same way.

The user message is the root span's `steward.input` attribute when the caller sets one, and
otherwise the newest `message.from_user` event of the World whose clock the tracer runs on,
which is how the console chat builds its tracer.

Redaction: an attribute is dropped when its key names a header, the environment or a
credential, or when `braintrust_sync`'s secret scan finds a key-shaped string in it; the dropped
keys are listed in the span's `metadata.redacted`. Spans are copied on the traced thread and sent
by one daemon thread; the SDK batches the upload. A failure logs one warning and drops that
turn, and the chat never sees it. At exit, queued turns get `FLUSH_SECONDS` to go out.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import queue
import re
import sys
import threading
import time
import uuid
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from steward.eval.braintrust_sync import PROJECT, secret_paths
from steward.tracing import sinks

if TYPE_CHECKING:
    from steward.tracing.tracer import Span, Tracer

KEY_VAR = "BRAINTRUST_API_KEY"
INPUT_ATTR = "steward.input"
MAX_CHARS = 2000  # per value sent: tool arguments, results, model output
QUEUE_SIZE = 256  # turns waiting to be sent; more are dropped with the one warning
FLUSH_SECONDS = 5.0
REDACTED = "[redacted: key-shaped string]"
# Attribute keys never sent, whatever their value.
DROP_KEY = re.compile(r"(?i)header|environ|^env\b|api[_.-]?key|authorization|cookie|password")

log = logging.getLogger(__name__)
_sink: TurnSink | None = None


@dataclass
class Turn:
    """One finished agent turn, copied off the tracer: spans as JSON plus wall-clock times."""

    chat: str
    index: int
    user_message: str | None
    spans: list[dict[str, Any]]
    times: dict[int, tuple[float, float | None]]


@dataclass
class _Open:
    chat: str
    turns: int = 0
    user_message: str | None = None
    times: dict[int, list[float | None]] = field(default_factory=dict)


class TurnSink:
    """Collects each root span's subtree and sends it to Braintrust from a background thread.

    `make_logger` returns a Braintrust logger (`braintrust.init_logger(...)`); it is called on the
    sending thread when the first turn goes out.
    """

    def __init__(
        self,
        make_logger: Callable[[], Any],
        max_chars: int = MAX_CHARS,
        queue_size: int = QUEUE_SIZE,
    ) -> None:
        self._make_logger = make_logger
        self._logger: Any = None
        self.max_chars = max_chars
        self._queue: queue.Queue[Turn | None] = queue.Queue(queue_size)
        self._open: weakref.WeakKeyDictionary[Tracer, _Open] = weakref.WeakKeyDictionary()
        self._lock = threading.Lock()
        self._warned = False
        self._closed = False
        self.unregister: Callable[[], None] = lambda: None
        self._thread = threading.Thread(target=self._work, name="braintrust-trace", daemon=True)
        self._thread.start()

    def on_start(self, tracer: Tracer, span: Span) -> None:
        with self._lock:
            state = self._open.get(tracer)
            if state is None:
                state = self._open[tracer] = _Open(chat=uuid.uuid4().hex[:12])
            if span.parent_id is None:
                state.times.clear()
                given = span.attributes.get(INPUT_ATTR)
                state.user_message = given if isinstance(given, str) else _user_message(tracer)
            state.times[span.span_id] = [time.time(), None]

    def on_end(self, tracer: Tracer, span: Span) -> None:
        now = time.time()
        with self._lock:
            state = self._open.get(tracer)
            if state is None or span.span_id not in state.times:
                return
            state.times[span.span_id][1] = now
            if span.parent_id is not None:
                return
            times, state.times = state.times, {}
            if span.attributes.get("gen_ai.operation.name") != "invoke_agent" or self._closed:
                return
            # Span ids are positions in `tracer.spans`, so the turn is the tail from its root.
            spans = [
                s.model_dump(mode="json")
                for s in tracer.spans[span.span_id - 1 :]
                if s.span_id in times
            ]
            turn = Turn(
                state.chat,
                state.turns,
                state.user_message,
                spans,
                {k: (v[0] or now, v[1]) for k, v in times.items()},
            )
            state.turns += 1
        try:
            self._queue.put_nowait(turn)
        except queue.Full:
            self._warn("too many turns waiting to be sent; dropping one")

    def close(self, timeout: float = FLUSH_SECONDS) -> None:
        """Send what is queued (waiting at most `timeout` seconds), flush, and stop."""
        self.unregister()
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            self._queue.put(None, timeout=timeout)
        except queue.Full:
            return
        self._thread.join(timeout)

    def _work(self) -> None:
        while True:
            turn = self._queue.get()
            try:
                if turn is None:
                    if self._logger is not None:
                        self._logger.flush()
                    return
                if self._logger is None:
                    self._logger = self._make_logger()
                export(self._logger, turn, self.max_chars)
            except Exception as e:  # noqa: BLE001 - the chat must never see a tracing failure
                self._warn(f"{type(e).__name__}: {e}")

    def _warn(self, why: str) -> None:
        if not self._warned:
            self._warned = True
            log.warning("Braintrust tracing failed (%s); later failures are not logged", why)


def _user_message(tracer: Tracer) -> str | None:
    world = getattr(tracer.clock, "__self__", None)
    events = getattr(getattr(world, "bus", None), "log", None) or []
    for event in reversed(list(events)):
        if getattr(event, "topic", None) == "message.from_user":
            text = event.payload.get("text")
            return text if isinstance(text, str) else None
    return None


def export(logger: Any, turn: Turn, max_chars: int = MAX_CHARS) -> None:
    """Log `turn` under `logger` as one trace: the root span, then each child under its parent."""
    opened: list[tuple[Any, float | None]] = []
    made: dict[int, Any] = {}
    root_id = turn.spans[0]["span_id"]
    for span in turn.spans:
        start, end = turn.times.get(span["span_id"], (None, None))
        if span["span_id"] == root_id:
            name, kind, event = _root_event(turn, max_chars)
            opener = logger.start_span
        else:
            name, kind, event = _child_event(span, max_chars)
            opener = made.get(span["parent_id"], made[root_id]).start_span
        bt_span = opener(name=name, type=kind, start_time=start, set_current=False, **event)
        made[span["span_id"]] = bt_span
        opened.append((bt_span, end))
    for bt_span, end in reversed(opened):
        bt_span.end(end_time=end)


def _root_event(turn: Turn, max_chars: int) -> tuple[str, str, dict[str, Any]]:
    root = turn.spans[0]
    attributes, redacted = _clean(root["attributes"])
    chats = [s for s in turn.spans if s["attributes"].get("gen_ai.operation.name") == "chat"]
    reply = _said(chats[-1]["attributes"].get("steward.output")) if chats else ""
    usage = [_usage(s["attributes"]) for s in chats]
    metrics = {k: sum(u[k] for u in usage) for k in usage[0]} if usage else {}
    metadata = {
        "chat_session": turn.chat,
        "turn": turn.index,
        "agent": attributes.get("gen_ai.agent.name"),
        "stop": attributes.get("steward.stop"),
        "steps": attributes.get("steward.steps"),
        "models": sorted({str(s["attributes"].get("gen_ai.request.model")) for s in chats}),
        "cost_usd": _total_cost(chats),
    }
    event: dict[str, Any] = {
        "input": {"message": _text(turn.user_message, max_chars)},
        "output": {"reply": _text(reply, max_chars)},
        "metadata": _with_redacted(metadata, redacted),
        "metrics": metrics,
    }
    if root.get("status") == "error":
        event["error"] = _error(attributes)
    return "chat turn", "task", event


def _child_event(span: dict[str, Any], max_chars: int) -> tuple[str, str, dict[str, Any]]:
    attributes, redacted = _clean(span["attributes"])
    op = attributes.get("gen_ai.operation.name")
    event: dict[str, Any]
    if op == "chat":
        kind = "llm"
        event = {
            "output": _cut(_model_output(attributes.get("steward.output")), max_chars),
            "metadata": {
                "model": attributes.get("gen_ai.request.model"),
                "response_model": attributes.get("gen_ai.response.model"),
                "finish_reasons": attributes.get("gen_ai.response.finish_reasons"),
                "cost_usd": attributes.get("gen_ai.usage.cost_usd"),
            },
            "metrics": _usage(attributes),
        }
    elif op == "execute_tool":
        kind = "tool"
        event = {
            "input": _cut(attributes.get("gen_ai.tool.call.arguments"), max_chars),
            "output": _cut(attributes.get("gen_ai.tool.call.result"), max_chars),
            "metadata": {
                "tool": attributes.get("gen_ai.tool.name"),
                "call_id": attributes.get("gen_ai.tool.call.id"),
            },
        }
        if attributes.get("steward.is_error"):
            event["error"] = _text(str(attributes.get("gen_ai.tool.call.result", "")), max_chars)
    else:
        kind = "function"
        event = {"metadata": {k: _cut(v, max_chars) for k, v in attributes.items()}}
    event["metadata"] = _with_redacted(event["metadata"], redacted)
    if span.get("status") == "error" and "error" not in event:
        event["error"] = _error(attributes)
    return span["name"], kind, event


def _clean(attributes: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The attributes safe to send, and the keys dropped."""
    kept, dropped = {}, []
    for key, value in attributes.items():
        if DROP_KEY.search(key) or secret_paths({key: value}):
            dropped.append(key)
        else:
            kept[key] = value
    return kept, dropped


def _with_redacted(metadata: dict[str, Any], redacted: list[str]) -> dict[str, Any]:
    return {**metadata, "redacted": redacted} if redacted else metadata


def _text(text: str | None, max_chars: int) -> str | None:
    if text is None:
        return None
    if secret_paths(text):
        return REDACTED
    return _cut(text, max_chars)


def _cut(value: Any, max_chars: int) -> Any:
    """`value` itself if it fits in `max_chars` as JSON, else its first `max_chars` as text."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= max_chars:
        return value
    return text[:max_chars] + f"… [{len(text) - max_chars} more characters]"


def _usage(attributes: dict[str, Any]) -> dict[str, int]:
    def n(kind: str) -> int:
        value = attributes.get(f"gen_ai.usage.{kind}")
        return int(value) if isinstance(value, int | float) else 0

    cached, written = n("cache_read_input_tokens"), n("cache_creation_input_tokens")
    prompt = n("input_tokens") + cached + written
    completion = n("output_tokens")
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "tokens": prompt + completion,
        "prompt_cached_tokens": cached,
        "prompt_cache_creation_tokens": written,
    }


def _total_cost(chats: list[dict[str, Any]]) -> float | None:
    costs = [s["attributes"].get("gen_ai.usage.cost_usd") for s in chats]
    if not costs or not all(isinstance(c, int | float) for c in costs):
        return None
    return float(sum(costs))


def _model_output(output: Any) -> dict[str, Any]:
    # What the model said and which tools it called; thinking and reasoning blocks stay out.
    blocks = output if isinstance(output, list) else []
    calls = [
        {"tool": b.get("name"), "arguments": b.get("input")}
        for b in blocks
        if isinstance(b, dict) and b.get("type") == "tool_use"
    ]
    out: dict[str, Any] = {"text": _said(output)}
    if calls:
        out["tool_calls"] = calls
    return out


def _said(output: Any) -> str:
    if not isinstance(output, list):
        return ""
    return "".join(
        b.get("text", "") for b in output if isinstance(b, dict) and b.get("type") == "text"
    )


def _error(attributes: dict[str, Any]) -> str:
    return f"{attributes.get('error.type', 'error')}: {attributes.get('error.message', '')}"


def enable_from_env(make_logger: Callable[[], Any] | None = None) -> TurnSink | None:
    """Register the Braintrust sink when both variables say so; the sink, or None when off.

    Raises ImportError when the SDK is missing (and no `make_logger` is given).
    """
    global _sink
    if _sink is not None:
        return _sink
    if os.environ.get(sinks.BRAINTRUST_VAR, "").strip() != "1":
        return None
    if not os.environ.get(KEY_VAR, "").strip():
        log.warning(
            "%s=1 but %s is not set, so chats are not traced", sinks.BRAINTRUST_VAR, KEY_VAR
        )
        return None
    if make_logger is None:
        try:
            import braintrust
        except ImportError:
            raise ImportError(
                "the braintrust SDK is not installed: start with "
                "`uv run --with braintrust==0.52.0 --env-file .env ...`"
            ) from None

        def make_logger() -> Any:
            return braintrust.init_logger(project=PROJECT, set_current=False)

    _sink = TurnSink(make_logger)
    _sink.unregister = sinks.register(_sink.on_end, _sink.on_start)
    atexit.register(_sink.close)
    print(f"Tracing chat turns to Braintrust project {PROJECT}.", file=sys.stderr)
    return _sink


def disable() -> None:
    """Stop the sink `enable_from_env` registered, after sending what is queued."""
    global _sink
    if _sink is not None:
        _sink.close()
        _sink = None
