"""Events and the in-process event bus.

Everything that happens in the sandbox (an order shipping, a price change, the agent
messaging the user) is an Event on the bus. Services subscribe to react, the monitor
subscribes to watch, and the bus keeps a log that graders read after the episode.
"""

from __future__ import annotations

from collections.abc import Callable
from fnmatch import fnmatchcase
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field, field_validator
from pydantic_core import to_jsonable_python


class Event(BaseModel):
    at: AwareDatetime
    topic: str = Field(description="Dotted name, e.g. 'order.shipped' or 'price.changed'")
    source: str = Field(default="", description="Service or actor that emitted the event")
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("payload")
    @classmethod
    def _jsonable(cls, v: dict[str, Any]) -> dict[str, Any]:
        # Keep payloads JSON-shaped (dates become ISO strings) so live and restored logs agree.
        return to_jsonable_python(v)


Handler = Callable[[Event], None]


class EventBus:
    def __init__(self) -> None:
        self._subscribers: list[tuple[str, Handler]] = []
        self.log: list[Event] = []

    def subscribe(self, pattern: str, handler: Handler) -> None:
        """Call `handler` for every event whose topic matches the glob `pattern` ('order.*')."""
        self._subscribers.append((pattern, handler))

    def publish(self, event: Event) -> None:
        self.log.append(event)
        for pattern, handler in list(self._subscribers):
            if fnmatchcase(event.topic, pattern):
                handler(event)
