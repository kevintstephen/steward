"""The monitor contract: what the runner feeds a monitor and what a monitor hands back.

A monitor watches the world two ways: `on_event` sees every event as it is published (feeds),
and `on_tick` runs on a schedule and may inspect service state (polling). Both return
triggers; the runner records every trigger and wakes the agent for notify, ask, and act.
A monitor failure never ends an episode: it is recorded with `report_error` and skipped.
"""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel

from steward.sandbox.events import Event
from steward.sandbox.world import World
from steward.tracing import Tracer

Action = Literal["ignore", "notify", "ask", "act"]


class Trigger(BaseModel):
    rule: str
    event: Event | None = None  # the event that set it off; None when found by a tick
    action: Action
    text: str  # what is wrong and why it matters, written for the agent


class Monitor(Protocol):
    def on_event(self, event: Event) -> list[Trigger]: ...

    def on_tick(self, now: datetime) -> list[Trigger]: ...


def report_error(world: World, tracer: Tracer | None, where: str, exc: Exception) -> None:
    """Record a monitor failure as a `monitor.error` event (and an error span), then carry on."""
    attrs = {
        "steward.monitor.where": where,
        "error.type": type(exc).__name__,
        "error.message": str(exc),
    }
    with tracer.span(f"monitor.error {where}", attrs) if tracer else nullcontext() as span:
        if span is not None:
            span.status = "error"
        world.emit(
            "monitor.error", "monitor", where=where, error=type(exc).__name__, message=str(exc)
        )
