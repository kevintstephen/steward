"""The sandbox world: simulated clock, event bus, and the services that hold all state.

A World is built from a task's environment, driven by the agent and the clock, and
snapshotted at the end so graders can check the final state.
"""

from __future__ import annotations

import heapq
from abc import ABC
from datetime import datetime, timedelta
from typing import Any, ClassVar

from pydantic import AwareDatetime, BaseModel, Field

from steward.sandbox.clock import SimClock
from steward.sandbox.events import Event, EventBus


class ServiceError(Exception):
    """A request the service rejects (unknown id, sold out, bad payment). Shown to the agent."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class Service(ABC):
    """A simulated service (merchant, calendar, email, ...).

    Subclasses set `kind` and `State`, keep all mutable data in `self.state` so it can be
    snapshotted, and override `attach` to subscribe to events. An instance's `name` (e.g.
    "hotels-r-us") defaults to its kind (e.g. "hotel"), so one class can back several services.
    """

    kind: ClassVar[str]
    State: ClassVar[type[BaseModel]]

    def __init__(self, seed: dict[str, Any] | None = None, name: str | None = None) -> None:
        self.name = name or self.kind
        self.state = self.State.model_validate(seed or {})
        self.world: World | None = None

    @property
    def w(self) -> World:
        if self.world is None:
            raise RuntimeError(f"service {self.name!r} is not registered with a world")
        return self.world

    def emit(self, topic: str, **payload: Any) -> Event:
        return self.w.emit(topic, self.name, **payload)

    def attach(self, world: World) -> None:
        self.world = world

    def dump_state(self) -> dict[str, Any]:
        return self.state.model_dump(mode="json")

    def load_state(self, data: dict[str, Any]) -> None:
        self.state = self.State.model_validate(data)


class WorldSnapshot(BaseModel):
    now: AwareDatetime
    services: dict[str, dict[str, Any]]
    pending: list[Event] = Field(description="Scheduled events that have not fired yet")
    log: list[Event] = Field(description="Every event published so far, in order")


class World:
    def __init__(self, start: datetime) -> None:
        self.clock = SimClock(start)
        self.bus = EventBus()
        self.services: dict[str, Service] = {}
        self._pending: list[tuple[datetime, int, Event]] = []
        self._seq = 0

    def now(self) -> datetime:
        return self.clock.now()

    def register(self, service: Service) -> None:
        if service.name in self.services:
            raise ValueError(f"service already registered: {service.name}")
        self.services[service.name] = service
        service.attach(self)

    def emit(self, topic: str, source: str = "", **payload: Any) -> Event:
        """Publish an event that happens now."""
        event = Event(at=self.now(), topic=topic, source=source, payload=payload)
        self.bus.publish(event)
        return event

    def schedule(self, event: Event) -> None:
        """Queue an event to fire when the clock reaches `event.at`."""
        if event.at < self.now():
            raise ValueError(f"cannot schedule an event in the past: {event.at}")
        # The sequence number keeps same-time events in the order they were scheduled.
        heapq.heappush(self._pending, (event.at, self._seq, event))
        self._seq += 1

    def advance_to(self, t: datetime) -> list[Event]:
        """Move the clock to `t`, firing scheduled events in time order. Returns the fired events.

        Handlers may schedule further events; those fire too if they fall at or before `t`.
        """
        if t < self.now():
            raise ValueError(f"cannot advance backwards: {t} < {self.now()}")
        fired = []
        while self._pending and self._pending[0][0] <= t:
            at, _, event = heapq.heappop(self._pending)
            self.clock.set(at)
            self.bus.publish(event)
            fired.append(event)
        self.clock.set(t)
        return fired

    def advance(self, delta: timedelta) -> list[Event]:
        return self.advance_to(self.now() + delta)

    def snapshot(self) -> WorldSnapshot:
        return WorldSnapshot(
            now=self.now(),
            services={name: s.dump_state() for name, s in self.services.items()},
            pending=[e for _, _, e in sorted(self._pending)],
            log=list(self.bus.log),
        )

    def restore(self, snap: WorldSnapshot) -> None:
        """Reset state to `snap`. The same services must already be registered."""
        if set(snap.services) != set(self.services):
            raise ValueError("snapshot services do not match registered services")
        for name, data in snap.services.items():
            self.services[name].load_state(data)
        self.clock = SimClock(snap.now)
        self.bus.log = list(snap.log)
        self._pending = []
        for event in snap.pending:
            self.schedule(event)
