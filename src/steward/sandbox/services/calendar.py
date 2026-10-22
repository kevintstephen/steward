"""Synthetic calendar.

Every change goes through an event, and state changes only in the event handlers. API calls
by the agent and scripted changes in a task (a trip that moves, a meeting someone else adds)
take the same path, and the monitor sees both. Events, with `source` set to this service:
  calendar.event_created  {full event}
  calendar.event_updated  {id, ...changed fields}
  calendar.event_deleted  {id}
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from steward.sandbox.events import Event
from steward.sandbox.world import Service, ServiceError, World

UPDATABLE = {"title", "start", "end", "location", "description"}


class CalendarEvent(BaseModel):
    id: str
    title: str
    start: AwareDatetime
    end: AwareDatetime
    location: str = ""
    description: str = ""

    @model_validator(mode="after")
    def _end_after_start(self) -> CalendarEvent:
        if self.end <= self.start:
            raise ValueError("event end must be after start")
        return self


class CalendarState(BaseModel):
    events: list[CalendarEvent] = Field(default_factory=list)
    next_id: int = 1


class Calendar(Service):
    kind = "calendar"
    State = CalendarState
    state: CalendarState

    def attach(self, world: World) -> None:
        super().attach(world)
        world.bus.subscribe("calendar.event_created", self._on_created)
        world.bus.subscribe("calendar.event_updated", self._on_updated)
        world.bus.subscribe("calendar.event_deleted", self._on_deleted)

    # --- API ---------------------------------------------------------------------------

    def list_events(self, start: datetime, end: datetime) -> list[CalendarEvent]:
        """Events overlapping [start, end), in start order."""
        hits = [e for e in self.state.events if e.start < end and e.end > start]
        return sorted(hits, key=lambda e: e.start)

    def search(self, query: str) -> list[CalendarEvent]:
        """Events whose title, location, or description contains `query` (case-insensitive)."""
        q = query.casefold()
        hits = [
            e
            for e in self.state.events
            if q in e.title.casefold()
            or q in e.location.casefold()
            or q in e.description.casefold()
        ]
        return sorted(hits, key=lambda e: e.start)

    def get_event(self, event_id: str) -> CalendarEvent:
        return self._event(event_id)

    def create_event(
        self,
        title: str,
        start: datetime,
        end: datetime,
        location: str = "",
        description: str = "",
    ) -> CalendarEvent:
        taken = {e.id for e in self.state.events}
        while f"evt-{self.state.next_id}" in taken:  # skip ids used by seeded events
            self.state.next_id += 1
        event = CalendarEvent(
            id=f"evt-{self.state.next_id}",
            title=title,
            start=start,
            end=end,
            location=location,
            description=description,
        )
        self.emit("calendar.event_created", **event.model_dump())
        return self._event(event.id)

    def update_event(self, event_id: str, **changes: Any) -> CalendarEvent:
        current = self._event(event_id)
        unknown = set(changes) - UPDATABLE
        if unknown:
            raise ServiceError("invalid_field", f"cannot update {sorted(unknown)}")
        # Validate before emitting so a bad update never reaches the log.
        try:
            CalendarEvent.model_validate({**current.model_dump(), **changes})
        except ValueError as e:
            raise ServiceError("invalid_event", str(e)) from e
        self.emit("calendar.event_updated", id=event_id, **changes)
        return self._event(event_id)

    def delete_event(self, event_id: str) -> None:
        self._event(event_id)
        self.emit("calendar.event_deleted", id=event_id)

    # --- Event handlers: the only place state changes ----------------------------------

    def _mine(self, event: Event) -> bool:
        return event.source == self.name

    def _on_created(self, event: Event) -> None:
        if self._mine(event):
            self.state.events.append(CalendarEvent.model_validate(event.payload))
            self.state.next_id += 1

    def _on_updated(self, event: Event) -> None:
        if self._mine(event):
            i, current = self._index(event.payload["id"])
            self.state.events[i] = CalendarEvent.model_validate(
                {**current.model_dump(), **event.payload}
            )

    def _on_deleted(self, event: Event) -> None:
        if self._mine(event):
            i, _ = self._index(event.payload["id"])
            del self.state.events[i]

    # --- Internals ---------------------------------------------------------------------

    def _index(self, event_id: str) -> tuple[int, CalendarEvent]:
        for i, e in enumerate(self.state.events):
            if e.id == event_id:
                return i, e
        raise ServiceError("not_found", f"no calendar event {event_id!r}")

    def _event(self, event_id: str) -> CalendarEvent:
        return self._index(event_id)[1]
