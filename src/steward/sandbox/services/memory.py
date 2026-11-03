"""What the agent knows about the user: preferences, addresses, and past orders.

Every change goes through an event, and state changes only in the event handler, same as the
calendar. A task seeds preferences and addresses from `environment.memory`. `view()` is what the
monitor holds, so a write made during the episode is visible the next time a rule reads addresses.

A checkout fills in a past order from the merchant's own events. `payment.captured` opens the
record; `booking.confirmed` or `order.placed` replaces it with the stay or the shipment, so one
purchase is one record. Cancels, refunds, shipping, and address changes update that record.

Events, with `source` set to this service:
  memory.updated  {preferences?: {...}, addresses?: {...}}  each map is a merge, not a replacement
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from steward.sandbox.events import Event
from steward.sandbox.orders import Address
from steward.sandbox.world import Service, ServiceError, World

Preference = str | int | float | bool | None
_ADDRESS_KEYS = ("line1", "city", "state", "zip")


def _booking_summary(payload: dict[str, Any]) -> str:
    """One line for a hotel stay or a flight; `booking.confirmed` comes from both kinds of merchant."""
    if "hotel_id" in payload:
        return f"{payload['hotel_id']} {payload['check_in']} to {payload['check_out']}"
    if "flight_id" in payload:
        return f"{payload['flight_id']} departs {payload['depart_at']}"
    return str(payload["id"])


class PastOrder(BaseModel):
    merchant: str
    id: str
    kind: Literal["booking", "order", "payment"] = "payment"
    status: str = "recorded"
    total_cents: int = 0
    refunded_cents: int = 0
    summary: str = ""
    ship_to: str = ""


class MemoryState(BaseModel):
    preferences: dict[str, Preference] = Field(default_factory=dict)
    addresses: dict[str, Address] = Field(default_factory=dict)
    orders: list[PastOrder] = Field(default_factory=list)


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
        world.bus.subscribe("payment.captured", self._on_captured)
        world.bus.subscribe("payment.refunded", self._on_refunded)
        world.bus.subscribe("booking.confirmed", self._on_booking_confirmed)
        world.bus.subscribe("booking.cancelled", self._on_booking_cancelled)
        world.bus.subscribe("order.placed", self._on_order_placed)
        world.bus.subscribe("order.address_changed", self._on_address_changed)
        world.bus.subscribe("order.shipped", self._on_order_shipped)

    def read(self) -> dict[str, Any]:
        """Preferences, addresses, and past orders, as a plain JSON dict."""
        return self.state.model_dump(mode="json")

    def view(self) -> MemoryView:
        """Live read for the monitor. Holds no copy of the state."""
        return MemoryView(self)

    def search(self, query: str) -> dict[str, Any]:
        """Preferences, addresses, and past orders whose text contains `query` (any case)."""
        needle = query.casefold()
        data = self.read()
        return {
            "preferences": {
                key: value
                for key, value in data["preferences"].items()
                if needle in key.casefold() or needle in str(value).casefold()
            },
            "addresses": {
                label: address
                for label, address in data["addresses"].items()
                if needle in label.casefold() or needle in json.dumps(address).casefold()
            },
            "orders": [order for order in data["orders"] if needle in json.dumps(order).casefold()],
        }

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

    def _on_captured(self, event: Event) -> None:
        order_id = str(event.payload["order_id"])
        amount = int(event.payload["amount_cents"])
        if self._find(event.source, order_id):
            self._upsert(event.source, order_id, total_cents=amount)
            return
        self._upsert(
            event.source,
            order_id,
            kind="payment",
            status="paid",
            total_cents=amount,
            summary=f"payment {order_id}",
        )

    def _on_refunded(self, event: Event) -> None:
        order_id = str(event.payload["order_id"])
        amount = int(event.payload["amount_cents"])
        if self._find(event.source, order_id):
            self._upsert(event.source, order_id, refunded_cents=amount)
            return
        self._upsert(
            event.source,
            order_id,
            kind="payment",
            status="refunded",
            refunded_cents=amount,
            summary=f"refund {order_id}",
        )

    def _on_booking_confirmed(self, event: Event) -> None:
        payload = event.payload
        self._upsert(
            event.source,
            str(payload["id"]),
            kind="booking",
            status=str(payload.get("status", "confirmed")),
            total_cents=int(payload["total_cents"]),
            summary=_booking_summary(payload),
        )

    def _on_booking_cancelled(self, event: Event) -> None:
        order_id = str(event.payload["booking_id"])
        fields: dict[str, Any] = {
            "status": "cancelled",
            "refunded_cents": int(event.payload.get("refunded_cents", 0)),
        }
        if self._find(event.source, order_id) is None:
            fields["kind"] = "booking"
            fields["summary"] = order_id
        self._upsert(event.source, order_id, **fields)

    def _on_order_placed(self, event: Event) -> None:
        payload = event.payload
        self._upsert(
            event.source,
            str(payload["order_id"]),
            kind="order",
            status="placed",
            total_cents=int(payload["total_cents"]),
            summary=_item_summary(payload.get("items")) or str(payload["order_id"]),
            ship_to=_where(payload.get("ship_to")),
        )

    def _on_address_changed(self, event: Event) -> None:
        order_id = str(event.payload["order_id"])
        fields: dict[str, Any] = {"ship_to": _where(event.payload.get("ship_to"))}
        if self._find(event.source, order_id) is None:
            fields.update(kind="order", status="placed", summary=order_id)
        self._upsert(event.source, order_id, **fields)

    def _on_order_shipped(self, event: Event) -> None:
        order_id = str(event.payload["order_id"])
        fields: dict[str, Any] = {"status": "shipped"}
        if self._find(event.source, order_id) is None:
            fields.update(kind="order", summary=order_id)
        if event.payload.get("ship_to") is not None:
            fields["ship_to"] = _where(event.payload.get("ship_to"))
        self._upsert(event.source, order_id, **fields)

    def _find(self, merchant: str, order_id: str) -> PastOrder | None:
        for order in self.state.orders:
            if order.merchant == merchant and order.id == order_id:
                return order
        return None

    def _upsert(self, merchant: str, order_id: str, **fields: Any) -> None:
        current = self._find(merchant, order_id)
        if current is None:
            self.state.orders.append(PastOrder(merchant=merchant, id=order_id, **fields))
            return
        for key, value in fields.items():
            setattr(current, key, value)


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


def _where(value: Any) -> str:
    if isinstance(value, dict):
        return ", ".join(str(value[key]) for key in _ADDRESS_KEYS if value.get(key))
    return "" if value is None else str(value)


def _item_summary(items: Any) -> str:
    if not isinstance(items, list):
        return ""
    parts = []
    for item in items:
        if isinstance(item, dict) and item.get("name"):
            qty = item.get("qty", 1)
            parts.append(str(item["name"]) if qty in (1, None) else f"{item['name']} x{qty}")
    return ", ".join(parts)
