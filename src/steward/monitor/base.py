"""The monitor contract: what the runner feeds a monitor and what a monitor hands back.

A monitor watches the world two ways: `on_event` sees every event as it is published (feeds),
and `on_tick` runs on a schedule and may inspect service state (polling). Both return
triggers; the runner records every trigger and wakes the agent for notify, ask, and act.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel

from steward.sandbox.events import Event

Action = Literal["ignore", "notify", "ask", "act"]


class Trigger(BaseModel):
    rule: str
    event: Event | None = None  # the event that set it off; None when found by a tick
    action: Action
    text: str  # what is wrong and why it matters, written for the agent


class Monitor(Protocol):
    def on_event(self, event: Event) -> list[Trigger]: ...

    def on_tick(self, now: datetime) -> list[Trigger]: ...
