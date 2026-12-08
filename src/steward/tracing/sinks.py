"""Process-wide span sinks: hooks every `Tracer` calls when a span starts and ends.

    unregister = sinks.register(on_end, on_start=None)

A hook takes `(tracer, span)` and runs on the thread that opened the span, so it should be
quick (copy what it needs and hand the rest to a thread of its own). A hook that raises is
logged once and otherwise ignored: a sink can never change what a traced run does.

The first `Tracer` made in a process loads the opt-in sinks: when `STEWARD_TRACE_TO_BRAINTRUST`
is `1`, `steward.eval.braintrust_trace.enable_from_env()` registers the Braintrust sink. Without
that variable nothing is imported and no sink is registered.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from steward.tracing.tracer import Span, Tracer

SpanHook = Callable[["Tracer", "Span"], None]
BRAINTRUST_VAR = "STEWARD_TRACE_TO_BRAINTRUST"

log = logging.getLogger(__name__)
_lock = threading.Lock()
_starts: list[SpanHook] = []
_ends: list[SpanHook] = []
_failed: set[int] = set()  # ids of hooks that raised, so each is logged once
_autoloaded = False


def register(on_end: SpanHook, on_start: SpanHook | None = None) -> Callable[[], None]:
    """Call `on_end` (and `on_start`) for every span of every tracer; returns an unregister."""
    with _lock:
        _ends.append(on_end)
        if on_start is not None:
            _starts.append(on_start)

    def unregister() -> None:
        with _lock:
            if on_end in _ends:
                _ends.remove(on_end)
            if on_start is not None and on_start in _starts:
                _starts.remove(on_start)

    return unregister


def started(tracer: Tracer, span: Span) -> None:
    _call(_starts, tracer, span)


def ended(tracer: Tracer, span: Span) -> None:
    _call(_ends, tracer, span)


def _call(hooks: list[SpanHook], tracer: Tracer, span: Span) -> None:
    if not hooks:
        return
    with _lock:
        current = list(hooks)
    for hook in current:
        try:
            hook(tracer, span)
        except Exception:  # noqa: BLE001 - a sink must never break the traced run
            if id(hook) not in _failed:
                _failed.add(id(hook))
                log.warning("trace sink %r failed; its later failures are not logged", hook)


def autoload() -> None:
    """Register the opt-in sinks the environment asks for, once per process."""
    global _autoloaded
    if _autoloaded:
        return
    _autoloaded = True
    if os.environ.get(BRAINTRUST_VAR, "").strip() != "1":
        return
    try:
        from steward.eval.braintrust_trace import enable_from_env

        enable_from_env()
    except Exception as e:  # noqa: BLE001 - tracing stays off; the run goes on
        log.warning("Braintrust tracing is off: %s: %s", type(e).__name__, e)
