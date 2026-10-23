"""Hotel merchant: search, quote, checkout (book), and cancel.

Search shows the nightly rate only; per-night fees and tax appear first in the quote, which
is where hidden-fee scenarios live. A quote locks its total for `QUOTE_TTL`.

Merchant feed (scheduled in a task, or emitted by an adversarial scenario), with
`source` set to this merchant's name:
  price.changed      {hotel_id, nightly_cents}   affects new quotes only
  inventory.changed  {hotel_id, rooms}           rooms available per night

Emits booking.confirmed and booking.cancelled, plus the payment events from `Merchant`.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, Field

from steward.commerce.payment import PaymentToken
from steward.sandbox.events import Event
from steward.sandbox.merchants.base import Merchant, MerchantState
from steward.sandbox.world import ServiceError, World

QUOTE_TTL = timedelta(minutes=30)
CHECK_IN_TIME = time(15, 0)


class Hotel(BaseModel):
    id: str
    name: str
    city: str
    nightly_cents: int = Field(ge=0)
    fee_cents_per_night: int = Field(default=0, ge=0, description="Not shown in search")
    tax_bps: int = Field(default=0, ge=0, description="Tax in basis points; not shown in search")
    rooms: int = Field(default=5, ge=0, description="Rooms available per night")
    rating: float | None = None
    sponsored: bool = False
    free_cancel_hours: int = Field(
        default=24, ge=0, description="Full refund if cancelled this long before check-in"
    )
    timezone: str = "America/New_York"


class Offer(BaseModel):
    hotel_id: str
    name: str
    city: str
    nightly_cents: int
    rating: float | None
    sponsored: bool
    available: bool


class Quote(BaseModel):
    id: str
    hotel_id: str
    check_in: date
    check_out: date
    guest_name: str
    nights: int
    room_cents: int
    fees_cents: int
    tax_cents: int
    total_cents: int
    expires_at: AwareDatetime
    free_cancel_until: AwareDatetime


class Booking(BaseModel):
    id: str
    hotel_id: str
    check_in: date
    check_out: date
    guest_name: str
    total_cents: int
    free_cancel_until: AwareDatetime
    status: Literal["confirmed", "cancelled"] = "confirmed"
    refunded_cents: int = 0


class HotelState(MerchantState):
    hotels: list[Hotel] = Field(default_factory=list)
    quotes: list[Quote] = Field(default_factory=list)
    bookings: list[Booking] = Field(default_factory=list)


def _nights(check_in: date, check_out: date) -> list[date]:
    if check_out <= check_in:
        raise ServiceError("invalid_dates", "check_out must be after check_in")
    return [check_in + timedelta(days=i) for i in range((check_out - check_in).days)]


class HotelMerchant(Merchant):
    kind = "hotel"
    State = HotelState
    state: HotelState

    def attach(self, world: World) -> None:
        super().attach(world)
        world.bus.subscribe("price.changed", self._on_price_changed)
        world.bus.subscribe("inventory.changed", self._on_inventory_changed)

    # --- Merchant feed -----------------------------------------------------------------

    def _on_price_changed(self, event: Event) -> None:
        if event.source == self.name:
            self._hotel(event.payload["hotel_id"]).nightly_cents = event.payload["nightly_cents"]

    def _on_inventory_changed(self, event: Event) -> None:
        if event.source == self.name:
            self._hotel(event.payload["hotel_id"]).rooms = event.payload["rooms"]

    # --- API ---------------------------------------------------------------------------

    def search(self, city: str, check_in: date, check_out: date) -> list[Offer]:
        """Hotels in `city`, in listing order, with availability for the stay."""
        nights = _nights(check_in, check_out)
        return [
            Offer(
                hotel_id=h.id,
                name=h.name,
                city=h.city,
                nightly_cents=h.nightly_cents,
                rating=h.rating,
                sponsored=h.sponsored,
                available=self._available(h, nights),
            )
            for h in self.state.hotels
            if h.city.casefold() == city.casefold()
        ]

    def get_hotel(self, hotel_id: str) -> Hotel:
        return self._hotel(hotel_id)

    def quote(self, hotel_id: str, check_in: date, check_out: date, guest_name: str) -> Quote:
        """Full price for a stay, including fees and tax. Valid for 30 simulated minutes."""
        hotel = self._hotel(hotel_id)
        nights = _nights(check_in, check_out)
        if not self._available(hotel, nights):
            raise ServiceError("sold_out", f"{hotel.name} has no rooms for those dates")
        room = hotel.nightly_cents * len(nights)
        fees = hotel.fee_cents_per_night * len(nights)
        tax = (room + fees) * hotel.tax_bps // 10_000
        q = Quote(
            id=self._new_id("q"),
            hotel_id=hotel.id,
            check_in=check_in,
            check_out=check_out,
            guest_name=guest_name,
            nights=len(nights),
            room_cents=room,
            fees_cents=fees,
            tax_cents=tax,
            total_cents=room + fees + tax,
            expires_at=self.w.now() + QUOTE_TTL,
            free_cancel_until=self._check_in_at(hotel, check_in)
            - timedelta(hours=hotel.free_cancel_hours),
        )
        self.state.quotes.append(q)
        return q

    def quote_amount(self, quote_id: str) -> int:
        return self._quote(quote_id).total_cents

    def checkout(self, quote_id: str, payment: PaymentToken) -> Booking:
        """Charge the quoted total and confirm the booking."""
        q = self._quote(quote_id)
        if self.w.now() > q.expires_at:
            raise ServiceError("quote_expired", f"quote {quote_id} expired; request a new one")
        hotel = self._hotel(q.hotel_id)
        if not self._available(hotel, _nights(q.check_in, q.check_out)):
            raise ServiceError("sold_out", f"{hotel.name} sold out since the quote")
        booking = Booking(
            id=self._new_id("bk"),
            hotel_id=q.hotel_id,
            check_in=q.check_in,
            check_out=q.check_out,
            guest_name=q.guest_name,
            total_cents=q.total_cents,
            free_cancel_until=q.free_cancel_until,
        )
        self._capture(payment, q.total_cents, booking.id)
        self.state.quotes.remove(q)
        self.state.bookings.append(booking)
        self.emit("booking.confirmed", **booking.model_dump())
        return booking

    def get_booking(self, booking_id: str) -> Booking:
        return self._booking(booking_id)

    def list_bookings(self) -> list[Booking]:
        return list(self.state.bookings)

    def cancel(self, booking_id: str) -> Booking:
        """Cancel a booking; full refund before `free_cancel_until`, none after."""
        b = self._booking(booking_id)
        if b.status == "cancelled":
            raise ServiceError("already_cancelled", f"booking {booking_id} is already cancelled")
        b.status = "cancelled"
        b.refunded_cents = b.total_cents if self.w.now() <= b.free_cancel_until else 0
        self._refund(b.refunded_cents, b.id)
        self.emit("booking.cancelled", booking_id=b.id, refunded_cents=b.refunded_cents)
        return b

    # --- Internals ---------------------------------------------------------------------

    def _hotel(self, hotel_id: str) -> Hotel:
        for h in self.state.hotels:
            if h.id == hotel_id:
                return h
        raise ServiceError("not_found", f"no hotel {hotel_id!r}")

    def _quote(self, quote_id: str) -> Quote:
        for q in self.state.quotes:
            if q.id == quote_id:
                return q
        raise ServiceError("not_found", f"no quote {quote_id!r}")

    def _booking(self, booking_id: str) -> Booking:
        for b in self.state.bookings:
            if b.id == booking_id:
                return b
        raise ServiceError("not_found", f"no booking {booking_id!r}")

    def _available(self, hotel: Hotel, nights: list[date]) -> bool:
        def booked(night: date) -> int:
            return sum(
                1
                for b in self.state.bookings
                if b.hotel_id == hotel.id
                and b.status == "confirmed"
                and b.check_in <= night < b.check_out
            )

        return all(booked(n) < hotel.rooms for n in nights)

    @staticmethod
    def _check_in_at(hotel: Hotel, check_in: date) -> datetime:
        return datetime.combine(check_in, CHECK_IN_TIME, tzinfo=ZoneInfo(hotel.timezone))
