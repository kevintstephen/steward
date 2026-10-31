"""booking_trip_mismatch: a hotel booking no longer matches the calendar trip it was made for."""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic_core import to_jsonable_python

from steward.monitor.rules import Finding, Rule, register
from steward.sandbox.services.calendar import Calendar, CalendarEvent
from steward.sandbox.world import Service, ServiceError, World


@register
class BookingTripMismatch(Rule):
    """A confirmed booking is linked to the calendar event whose dates it matched when first
    seen; if that event moves, the booking is flagged with its free-cancellation deadline.
    Only hotel-style bookings (`check_in` and `check_out` dates) are considered."""

    name = "booking_trip_mismatch"
    topics = ("booking.", "calendar.")

    def __init__(self, world: World, memory: dict[str, Any]) -> None:
        super().__init__(world, memory)
        # (hotel, booking id) -> (calendar, event id): ids are only unique within one calendar.
        self._links: dict[tuple[str, str], tuple[str, str]] = {}

    def check(self) -> list[Finding]:
        trips = {
            (cal.name, e.id): e
            for cal in self.world.services.values()
            if isinstance(cal, Calendar)
            for e in cal.state.events
        }
        findings = []
        for hotel in self.offering("list_bookings"):
            for booking in to_jsonable_python(hotel.list_bookings()):  # type: ignore[attr-defined]
                stay = _stay(booking)
                if stay is None or "id" not in booking or booking.get("status") != "confirmed":
                    continue
                link = (hotel.name, booking["id"])
                if link not in self._links:
                    trip_id = next((k for k, t in trips.items() if _trip_dates(t) == stay), None)
                    if trip_id is not None:
                        self._links[link] = trip_id
                    continue
                trip = trips.get(self._links[link])
                if trip is None or _trip_dates(trip) == stay:
                    continue
                start, end = _trip_dates(trip)
                text = (
                    f"Booking {booking['id']} at {hotel.name}{_hotel_name(hotel, booking)} is for "
                    f'{stay[0]} to {stay[1]}, but the calendar event "{trip.title}" now runs '
                    f"{start} to {end}. Free cancellation ends {booking.get('free_cancel_until')}."
                )
                findings.append(Finding((hotel.name, booking["id"], start, end), text))
        return findings


def _stay(booking: dict[str, Any]) -> tuple[date, date] | None:
    try:
        return date.fromisoformat(booking["check_in"]), date.fromisoformat(booking["check_out"])
    except (KeyError, TypeError, ValueError):
        return None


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
