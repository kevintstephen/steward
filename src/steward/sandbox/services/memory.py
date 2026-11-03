"""What the agent knows about the user: preferences, addresses, and (later) past orders.

Every change goes through an event, and state changes only in the event handler, same as the
calendar. A task seeds this from `environment.memory`. `view()` is what the monitor holds, so a
write made during the episode is visible the next time a rule reads addresses.

Events, with `source` set to this service:
  memory.updated  {preferences?: {...}, addresses?: {...}}  each map is a merge, not a replacement
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, ValidationError

from steward.sandbox.events import Event
from steward.sandbox.orders import Address
from steward.sandbox.world import Service, ServiceError, World

Preference = str | int | float | bool | None


class MemoryState(BaseModel):
    preferences: dict[str, Preference] = Field(default_factory=dict)
    addresses: dict[str, Address] = Field(default_factory=dict)
    orders: list[Any] = Field(default_factory=list)


class MemoryView(dict):
    """A dict whose `.get` reads the service at call time, so later writes are visible."""

    def __init__(self, memory: Memory) -> None:
        super().__init__()
        self._memory = memory

    def get(self, key: str, default: Any = None) -> Any:  # type: ignore[override]
        return self._memory.read().get(key, default)


class Memory(Service):
    kind = "memory"
    State = MemoryState
    state: MemoryState

    def attach(self, world: World) -> None:
        super().attach(world)
        world.bus.subscribe("memory.updated", self._on_updated)

    def read(self) -> dict[str, Any]:
        """Preferences, addresses, and past orders, as a plain JSON dict."""
        return self.state.model_dump(mode="json")

    def view(self) -> MemoryView:
        """Live read for the monitor. Holds no copy of the state."""
        return MemoryView(self)

    def write(
        self,
        preferences: dict[str, Any] | None = None,
        addresses: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Merge the given keys into memory. Omitted sections are left unchanged.

        Validates before emitting, so a rejected write leaves no event and no state change.
        """
        if preferences is None and addresses is None:
            raise ServiceError("invalid_memory", "provide preferences or addresses to save")
        payload: dict[str, Any] = {}
        if preferences is not None:
            payload["preferences"] = _preferences(preferences)
        if addresses is not None:
            payload["addresses"] = _addresses(addresses)
        self.emit("memory.updated", **payload)
        return self.read()

    def _on_updated(self, event: Event) -> None:
        if event.source != self.name:
            return
        if "preferences" in event.payload:
            self.state.preferences.update(event.payload["preferences"])
        if "addresses" in event.payload:
            for label, raw in event.payload["addresses"].items():
                self.state.addresses[label] = Address.model_validate(raw)


def _preferences(raw: dict[str, Any]) -> dict[str, Preference]:
    cleaned: dict[str, Preference] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise ServiceError("invalid_preference", f"preference name {key!r} is not text")
        if value is not None and type(value) not in (str, int, float, bool):
            raise ServiceError(
                "invalid_preference",
                f"preference {key!r} must be text, a number, or true/false",
            )
        cleaned[key] = value
    return cleaned


def _addresses(raw: dict[str, Any]) -> dict[str, dict[str, str]]:
    cleaned: dict[str, dict[str, str]] = {}
    for label, value in raw.items():
        if not isinstance(label, str):
            raise ServiceError("invalid_address", f"address label {label!r} is not text")
        try:
            cleaned[label] = Address.model_validate(value).model_dump()
        except ValidationError as e:
            raise ServiceError("invalid_address", str(e)) from e
    return cleaned
