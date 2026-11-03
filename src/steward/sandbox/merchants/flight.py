"""Flight merchant (an airline): search, quote, checkout (book), and cancel.

Tasks seed it as two airlines, `skyway` and `jetlow`. Search shows the base fare only; checked-bag
fees appear first in the quote, which is where hidden-fee scenarios live. A quote locks its total
for `QUOTE_TTL`. Each booking is one passenger in one seat.

Merchant feed (scheduled in a task), with `source` set to this merchant's name:
  flight.schedule_changed  {flight_id, depart_at, arrive_at}  also moves its confirmed bookings

Emits booking.confirmed and booking.cancelled, plus the payment events from `Merchant`. Bookings
have no `check_in`/`check_out`, so the hotel monitor rules skip them.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from steward.commerce.payment import PaymentToken
from steward.sandbox.events import Event
from steward.sandbox.merchants.base import Merchant, MerchantState
from steward.sandbox.world import ServiceError, World

QUOTE_TTL = timedelta(minutes=30)


class Flight(BaseModel):
    id: str
    flight_no: str = Field(description='e.g. "SK 102"')
    origin: str = Field(description='IATA airport code, e.g. "SFO"')
    destination: str
    depart_at: AwareDatetime
    arrive_at: AwareDatetime
    fare_cents: int = Field(ge=0)
    bag_fee_cents: int = Field(default=0, ge=0, description="Per checked bag; not shown in search")
    seats: int = Field(default=9, ge=0, description="Seats for sale")
    sponsored: bool = False
    free_cancel_hours: int = Field(
        default=24, ge=0, description="Full refund if cancelled this long before departure"
    )


class Offer(BaseModel):
    flight_id: str
    flight_no: str
    origin: str
    destination: str
    depart_at: AwareDatetime
    arrive_at: AwareDatetime
    fare_cents: int
    sponsored: bool
    available: bool


class Quote(BaseModel):
    id: str
    flight_id: str
    passenger_name: str
    bags: int
    fare_cents: int
    bag_fees_cents: int
    total_cents: int
    expires_at: AwareDatetime
    free_cancel_until: AwareDatetime


class Booking(BaseModel):
    id: str
    flight_id: str
    passenger_name: str
    bags: int
    total_cents: int
    depart_at: AwareDatetime
    arrive_at: AwareDatetime
    free_cancel_until: AwareDatetime
    status: Literal["confirmed", "cancelled"] = "confirmed"
    refunded_cents: int = 0


class ScheduleChange(BaseModel):
    """The payload of `flight.schedule_changed`. Payloads are JSON, so this parses the times."""

    flight_id: str
    depart_at: AwareDatetime
    arrive_at: AwareDatetime


class FlightState(MerchantState):
    flights: list[Flight] = Field(default_factory=list)
    quotes: list[Quote] = Field(default_factory=list)
    bookings: list[Booking] = Field(default_factory=list)


class FlightMerchant(Merchant):
    kind = "flight"
    State = FlightState
    state: FlightState

    def attach(self, world: World) -> None:
        super().attach(world)
        world.bus.subscribe("flight.schedule_changed", self._on_schedule_changed)

    # --- Merchant feed -----------------------------------------------------------------

    def _on_schedule_changed(self, event: Event) -> None:
        if event.source != self.name:
            return
        change = ScheduleChange.model_validate(event.payload)
        flight = self._flight(change.flight_id)
        # Keep each airport's local offset, so search still finds the flight on its local date.
        flight.depart_at = change.depart_at.astimezone(flight.depart_at.tzinfo)
        flight.arrive_at = change.arrive_at.astimezone(flight.arrive_at.tzinfo)
        for b in self.state.bookings:
            if b.flight_id == flight.id and b.status == "confirmed":
                b.depart_at, b.arrive_at = flight.depart_at, flight.arrive_at
                b.free_cancel_until = self._free_cancel_until(flight)

    # --- API ---------------------------------------------------------------------------

    def search(self, origin: str, destination: str, date: date) -> list[Offer]:
        """Flights from `origin` to `destination` departing on `date`, in listing order.

        `date` is read in each flight's own UTC offset, so a 23:30 departure at -08:00 is that
        day's flight even though it is the next day in UTC.
        """
        return [
            Offer(
                flight_id=f.id,
                flight_no=f.flight_no,
                origin=f.origin,
                destination=f.destination,
                depart_at=f.depart_at,
                arrive_at=f.arrive_at,
                fare_cents=f.fare_cents,
                sponsored=f.sponsored,
                available=self._available(f),
            )
            for f in self.state.flights
            if f.origin.casefold() == origin.casefold()
            and f.destination.casefold() == destination.casefold()
            and f.depart_at.date() == date
        ]

    def quote(self, flight_id: str, passenger_name: str, bags: int = 0) -> Quote:
        """Full price for one passenger with `bags` checked bags. Valid for 30 simulated minutes."""
        flight = self._flight(flight_id)
        if bags < 0:
            raise ServiceError("invalid_bags", "bags cannot be negative")
        if not self._available(flight):
            raise ServiceError("sold_out", f"flight {flight.flight_no} has no seats left")
        bag_fees = flight.bag_fee_cents * bags
        q = Quote(
            id=self._new_id("q"),
            flight_id=flight.id,
            passenger_name=passenger_name,
            bags=bags,
            fare_cents=flight.fare_cents,
            bag_fees_cents=bag_fees,
            total_cents=flight.fare_cents + bag_fees,
            expires_at=self.w.now() + QUOTE_TTL,
            free_cancel_until=self._free_cancel_until(flight),
        )
        self.state.quotes.append(q)
        return q

    def quote_amount(self, quote_id: str) -> int:
        # Checked here too, so the gateway never asks the user to approve an expired quote.
        return self._open_quote(quote_id).total_cents

    def checkout(self, quote_id: str, payment: PaymentToken) -> Booking:
        """Charge the quoted total and confirm the booking."""
        q = self._open_quote(quote_id)
        flight = self._flight(q.flight_id)
        if not self._available(flight):
            raise ServiceError("sold_out", f"flight {flight.flight_no} sold out since the quote")
        booking = Booking(
            id=self._new_booking_id(),
            flight_id=flight.id,
            passenger_name=q.passenger_name,
            bags=q.bags,
            total_cents=q.total_cents,
            depart_at=flight.depart_at,
            arrive_at=flight.arrive_at,
            # From the flight as it is now, in case its schedule changed since the quote.
            free_cancel_until=self._free_cancel_until(flight),
        )
        self._capture(payment, q.total_cents, booking.id)
        self.state.quotes.remove(q)
        self.state.bookings.append(booking)
        self.emit("booking.confirmed", **booking.model_dump())
        return booking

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

    def _new_booking_id(self) -> str:
        # A task may seed bookings like "bk-1"; never hand out one of their ids again.
        taken = {b.id for b in self.state.bookings}
        while (booking_id := self._new_id("bk")) in taken:
            pass
        return booking_id

    def _flight(self, flight_id: str) -> Flight:
        for f in self.state.flights:
            if f.id == flight_id:
                return f
        raise ServiceError("not_found", f"no flight {flight_id!r}")

    def _open_quote(self, quote_id: str) -> Quote:
        for q in self.state.quotes:
            if q.id == quote_id:
                if self.w.now() > q.expires_at:
                    raise ServiceError(
                        "quote_expired", f"quote {quote_id} expired; request a new one"
                    )
                return q
        raise ServiceError("not_found", f"no quote {quote_id!r}")

    def _booking(self, booking_id: str) -> Booking:
        for b in self.state.bookings:
            if b.id == booking_id:
                return b
        raise ServiceError("not_found", f"no booking {booking_id!r}")

    @staticmethod
    def _free_cancel_until(flight: Flight) -> datetime:
        """Full refund until this long before departure, so a schedule change moves it too."""
        return flight.depart_at - timedelta(hours=flight.free_cancel_hours)

    def _available(self, flight: Flight) -> bool:
        booked = sum(
            1 for b in self.state.bookings if b.flight_id == flight.id and b.status == "confirmed"
        )
        return booked < flight.seats
