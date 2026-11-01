"""booking_price_drop: a booked hotel now prices the same stay lower while it is still refundable.

The current price is worked out from the hotel's public listing (`get_hotel`) the way the hotel
merchant quotes it, so the rule never creates a quote or otherwise changes the world. Room
availability is not checked: the agent finds out from its own quote. Savings under
`MIN_SAVING_CENTS` are not worth interrupting the user for.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, ClassVar

from pydantic_core import to_jsonable_python

from steward.monitor.rules import Finding, Rule, register
from steward.sandbox.world import Service, ServiceError


@register
class BookingPriceDrop(Rule):
    """A confirmed booking is flagged when the same hotel, for the same dates, now costs at least
    `MIN_SAVING_CENTS` less in total and its free cancellation is still open. A further drop is a
    new finding; the finding goes away at the deadline or once the booking is cancelled."""

    name = "booking_price_drop"
    topics = ("price.", "booking.")
    MIN_SAVING_CENTS: ClassVar[int] = 1000

    def check(self) -> list[Finding]:
        now = self.world.now()
        findings = []
        for hotel in self.offering("list_bookings"):
            if not callable(getattr(hotel, "get_hotel", None)):
                continue
            for booking in to_jsonable_python(hotel.list_bookings()):  # type: ignore[attr-defined]
                stay = _open_stay(booking, now)
                if stay is None:
                    continue
                listing = _listing(hotel, booking["hotel_id"])
                price = _price(listing, (stay[1] - stay[0]).days) if listing else None
                if price is None:
                    continue
                saving = booking["total_cents"] - price
                if saving < self.MIN_SAVING_CENTS:
                    continue
                name = f" ({listing['name']})" if listing.get("name") else ""
                text = (
                    f"Booking {booking['id']} at {hotel.name}{name} for {stay[0]} to {stay[1]} "
                    f"cost {_dollars(booking['total_cents'])}; the same stay now costs "
                    f"{_dollars(price)} including fees and tax, {_dollars(saving)} less. Free "
                    f"cancellation ends {booking['free_cancel_until']}: rebooking at the new price "
                    f"and cancelling this booking before then gets a full refund."
                )
                findings.append(Finding((hotel.name, booking["id"], price), text))
        return findings


def _open_stay(booking: dict[str, Any], now: datetime) -> tuple[date, date] | None:
    """The stay's dates if the booking is confirmed, well formed, and still freely cancellable."""
    try:
        if booking["status"] != "confirmed" or not isinstance(booking["total_cents"], int):
            return None
        if now > datetime.fromisoformat(booking["free_cancel_until"]):
            return None
        stay = date.fromisoformat(booking["check_in"]), date.fromisoformat(booking["check_out"])
        return stay if booking["id"] and booking["hotel_id"] and stay[1] > stay[0] else None
    except (KeyError, TypeError, ValueError):
        return None


def _listing(hotel: Service, hotel_id: str) -> dict[str, Any] | None:
    try:
        return to_jsonable_python(hotel.get_hotel(hotel_id))  # type: ignore[attr-defined]
    except ServiceError:
        return None


def _price(listing: dict[str, Any], nights: int) -> int | None:
    """Total for `nights`, as the hotel merchant's `quote` computes it."""
    nightly = listing.get("nightly_cents")
    if not isinstance(nightly, int):
        return None
    room = nightly * nights
    fees = (listing.get("fee_cents_per_night") or 0) * nights
    return room + fees + (room + fees) * (listing.get("tax_bps") or 0) // 10_000


def _dollars(cents: int) -> str:
    return f"${cents / 100:,.2f}"
