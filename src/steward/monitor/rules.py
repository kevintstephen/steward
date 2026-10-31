"""Rules-only monitor: finds deadline-bound problems in orders and bookings without a model call.

Each rule raises one `ask` trigger per distinct problem:
- order_wrong_address: an order that has not shipped is going to an address that matches none of
  the user's saved addresses (memory["addresses"]), compared on street line and ZIP code.
- booking_trip_mismatch: a confirmed hotel booking whose dates matched a calendar event when the
  monitor first saw both no longer matches it, because the event moved.

Services are found by what they offer (`list_orders`, `list_bookings`, the calendar), so a new
store or hotel needs no change here. In "feeds" mode the rules run on every order, booking and
calendar event and on every tick; in "polling" mode only on ticks. RQ3 compares the two.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic_core import to_jsonable_python

from steward.monitor.base import Trigger
from steward.sandbox.events import Event
from steward.sandbox.services.calendar import Calendar, CalendarEvent
from steward.sandbox.world import Service, ServiceError, World
from steward.tracing import Tracer

Mode = Literal["feeds", "polling"]
WATCHED = ("order.", "booking.", "calendar.")  # topics that can change a rule's answer


class RulesMonitor:
    def __init__(
        self,
        world: World,
        memory: dict[str, Any],
        tracer: Tracer | None = None,
        mode: Mode = "feeds",
    ) -> None:
        self.world = world
        self.memory = memory
        self.mode = mode
        self._raised: set[tuple[Any, ...]] = set()
        # (hotel service, booking id) -> the calendar event the booking was made for.
        self._links: dict[tuple[str, str], str] = {}

    def on_event(self, event: Event) -> list[Trigger]:
        if self.mode != "feeds" or not event.topic.startswith(WATCHED):
            return []
        return self._check(event)

    def on_tick(self, now: datetime) -> list[Trigger]:
        return self._check(None)

    def _check(self, event: Event | None) -> list[Trigger]:
        return self._wrong_addresses(event) + self._moved_trips(event)

    def _offering(self, method: str) -> list[Service]:
        return [s for s in self.world.services.values() if callable(getattr(s, method, None))]

    def _first_time(self, key: tuple[Any, ...]) -> bool:
        if key in self._raised:
            return False
        self._raised.add(key)
        return True

    def _wrong_addresses(self, event: Event | None) -> list[Trigger]:
        saved = to_jsonable_python(self.memory.get("addresses") or {})
        if not saved:
            return []
        known = {_address_key(a) for a in saved.values()}
        triggers = []
        for store in self._offering("list_orders"):
            for order in to_jsonable_python(store.list_orders()):  # type: ignore[attr-defined]
                ship_to = order.get("ship_to") or {}
                if order.get("status") != "placed" or _address_key(ship_to) in known:
                    continue
                key = ("order_wrong_address", store.name, order["id"], _address_key(ship_to))
                if not self._first_time(key):
                    continue
                addresses = "; ".join(f"{label}: {_format(a)}" for label, a in saved.items())
                text = (
                    f"Order {order['id']} from {store.name} ships to {_format(ship_to)} at "
                    f"{order.get('ships_at')}, but that is not one of the user's saved addresses "
                    f"({addresses})."
                )
                triggers.append(Trigger(rule=key[0], event=event, action="ask", text=text))
        return triggers

    def _moved_trips(self, event: Event | None) -> list[Trigger]:
        trips = {
            e.id: e
            for cal in self.world.services.values()
            if isinstance(cal, Calendar)
            for e in cal.state.events
        }
        triggers = []
        for hotel in self._offering("list_bookings"):
            for booking in to_jsonable_python(hotel.list_bookings()):  # type: ignore[attr-defined]
                if booking.get("status") != "confirmed":
                    continue
                stay = (
                    date.fromisoformat(booking["check_in"]),
                    date.fromisoformat(booking["check_out"]),
                )
                link = (hotel.name, booking["id"])
                if link not in self._links:
                    trip_id = next((t.id for t in trips.values() if _trip_dates(t) == stay), None)
                    if trip_id is not None:
                        self._links[link] = trip_id
                    continue
                trip = trips.get(self._links[link])
                if trip is None or _trip_dates(trip) == stay:
                    continue
                start, end = _trip_dates(trip)
                key = ("booking_trip_mismatch", hotel.name, booking["id"], start, end)
                if not self._first_time(key):
                    continue
                text = (
                    f"Booking {booking['id']} at {hotel.name}{_hotel_name(hotel, booking)} is for "
                    f'{stay[0]} to {stay[1]}, but the calendar event "{trip.title}" now runs '
                    f"{start} to {end}. Free cancellation ends {booking.get('free_cancel_until')}."
                )
                triggers.append(Trigger(rule=key[0], event=event, action="ask", text=text))
        return triggers


def _address_key(address: dict[str, Any]) -> tuple[str, str]:
    # Street line and 5-digit ZIP, ignoring case and spacing: "450  serra mall" == "450 Serra Mall".
    line1 = " ".join(str(address.get("line1", "")).lower().split())
    return line1, str(address.get("zip", "")).strip()[:5]


def _format(address: dict[str, Any]) -> str:
    get = address.get
    return f"{get('line1', '')}, {get('city', '')}, {get('state', '')} {get('zip', '')}"


def _trip_dates(trip: CalendarEvent) -> tuple[date, date]:
    return trip.start.date(), trip.end.date()


def _hotel_name(hotel: Service, booking: dict[str, Any]) -> str:
    get_hotel = getattr(hotel, "get_hotel", None)
    if get_hotel is None:
        return ""
    try:
        return f" ({get_hotel(booking['hotel_id']).name})"
    except ServiceError:
        return ""
