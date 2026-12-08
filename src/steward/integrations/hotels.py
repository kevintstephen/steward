"""Real hotel rates from LiteAPI's sandbox, booked in Steward's sandbox.

LiteAPI answers a search with real hotels and real prices. `LiveHotelMerchant` puts them in an
ordinary sandbox hotel store, so the agent's hotel tools, the spending rules and the offer card
work unchanged. Booking stays simulated: no reservation is made with LiteAPI and no real card
is charged. Only a sandbox key is accepted (`places.api_key`).

The console chat adds the store when `STEWARD_LIVE_HOTELS=liteapi` and `LITEAPI_KEY` are both
set (`live_hotel_store`); otherwise nothing changes.

The agent gets prices in dollars and cancellation terms in words, because it misreads cents
(30347 as $30,347) and compares deadlines with the clock wrongly. A search keeps rates that
can't be cancelled for free and marks them, rather than dropping them: for a stay that starts
within a day or two, dropping them leaves an empty list and no reason for it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from steward.integrations.base import ProviderError, call, configured
from steward.integrations.places import BASE, KEY_VAR, headers, places
from steward.sandbox.merchants.base import QuoteLine
from steward.sandbox.merchants.hotel import Hotel, HotelMerchant, Offer, Quote, _nights
from steward.sandbox.world import ServiceError

LIVE_VAR = "STEWARD_LIVE_HOTELS"
# Names a model might use for New York; LiteAPI's city search wants "New York".
CITY_ALIASES = {
    "nyc": "New York",
    "new york city": "New York",
    "manhattan": "New York",
    "new york, ny": "New York",
}
US_STATES = frozenset(
    [
        "AL",
        "AK",
        "AZ",
        "AR",
        "CA",
        "CO",
        "CT",
        "DE",
        "DC",
        "FL",
        "GA",
        "HI",
        "ID",
        "IL",
        "IN",
        "IA",
        "KS",
        "KY",
        "LA",
        "ME",
        "MD",
        "MA",
        "MI",
        "MN",
        "MS",
        "MO",
        "MT",
        "NE",
        "NV",
        "NH",
        "NJ",
        "NM",
        "NY",
        "NC",
        "ND",
        "OH",
        "OK",
        "OR",
        "PA",
        "RI",
        "SC",
        "SD",
        "TN",
        "TX",
        "UT",
        "VT",
        "VA",
        "WA",
        "WV",
        "WI",
        "WY",
    ]
)
SIMULATED = "Simulated booking: nothing is reserved with the hotel and no real card is charged"


@dataclass(frozen=True)
class ProviderRate:
    """One bookable stay at one hotel, in USD cents."""

    hotel_id: str
    name: str
    total_cents: int
    room_cents: int
    fees_cents: int = 0
    tax_cents: int = 0
    rating: float | None = None
    free_cancel_until: datetime | None = None
    address: str = ""


class HotelProvider(Protocol):
    name: str
    label: str

    def search(
        self, city: str, check_in: date, check_out: date, prefer_refundable: bool = False
    ) -> list[ProviderRate]: ...


def city_key(city: str) -> str:
    return " ".join(city.casefold().replace(".", "").split())


def _where(city: str) -> tuple[str, str]:
    """(city name, country code) for a name search: "Austin, TX" is a US city, "Paris, FR" a
    country code, and a bare name is in the US."""
    if alias := CITY_ALIASES.get(city_key(city)):
        return alias, "US"
    name, _, suffix = city.partition(",")
    name, suffix = name.strip(), suffix.strip().upper()
    if not name or len(name) > 60:
        raise ServiceError("invalid_city", "Give a city name, like Chicago or Austin, TX")
    if len(suffix) == 2 and suffix not in US_STATES:
        return name, suffix
    return name, "US"


def _stars(score: Any) -> float | None:
    """LiteAPI rates hotels out of 10; Steward shows stars out of 5."""
    try:
        return round(float(score) / 2, 1)
    except (TypeError, ValueError):
        return None


def _deadline(policy: dict[str, Any]) -> datetime | None:
    """When free cancellation ends. LiteAPI sends a plain time ("2026-12-07 10:00:00") and its
    zone in a separate field ("GMT"); a zone that can't be read means UTC."""
    try:
        when = datetime.fromisoformat(str(policy["cancelTime"]).replace(" ", "T"))
    except (KeyError, ValueError):
        return None
    if when.tzinfo is None:
        zone = str(policy.get("timezone") or "UTC")
        try:
            tz = UTC if zone.upper() in ("GMT", "UTC", "Z") else ZoneInfo(zone)
        except (KeyError, ValueError):
            tz = UTC
        when = when.replace(tzinfo=tz)
    return when


def _cents(amount: Any) -> int:
    return round(float(amount) * 100)


class LiteApi:
    """LiteAPI (Nuitee): https://docs.liteapi.travel/reference/post_hotels-rates

    The key selects sandbox or production, and only a sandbox key is accepted.
    """

    name = "liteapi"
    label = "LiteAPI"
    BASE = BASE

    def __init__(self) -> None:
        self._headers = headers()  # raises NotConfigured or LiveKeyRefused

    def search(
        self, city: str, check_in: date, check_out: date, prefer_refundable: bool = False
    ) -> list[ProviderRate]:
        return self.map_rates(self.raw_search(city, check_in, check_out), prefer_refundable)

    def raw_search(self, city: str, check_in: date, check_out: date) -> Any:
        name, country = _where(city)
        # A label with its state or country ("Portland, ME") searches that exact place.
        place = places().resolve(city)
        where: dict[str, Any] = (
            {"placeId": place} if place else {"cityName": name, "countryCode": country}
        )
        body = {
            **where,
            "checkin": check_in.isoformat(),
            "checkout": check_out.isoformat(),
            "occupancies": [{"adults": 1}],
            "currency": "USD",
            "guestNationality": "US",
            "includeHotelData": True,  # names, addresses and ratings come back in hotels[]
            "limit": 10,
        }
        return call("POST", f"{self.BASE}/hotels/rates", headers=self._headers, json=body)

    @staticmethod
    def map_rates(data: Any, prefer_refundable: bool = False) -> list[ProviderRate]:
        """Each hotel's cheapest USD rate, from data[].roomTypes[].rates[].retailRate.

        Preferring free cancellation, each hotel's cheapest refundable rate instead; a hotel
        with none keeps its cheapest rate, marked not refundable, and comes last. Taxes and
        fees marked not included are paid at the hotel, so they're added: the total is what
        the traveler pays. A refundable rate ("RFN") is free to cancel until its first
        cancellation policy's time.
        """
        data = data if isinstance(data, dict) else {}
        hotels = {h.get("id"): h for h in data.get("hotels") or [] if isinstance(h, dict)}
        out: list[ProviderRate] = []
        later: list[ProviderRate] = []
        for entry in data.get("data") or []:
            hotel_id = str(entry.get("hotelId", ""))
            cheapest = refundable = None
            for room in entry.get("roomTypes") or []:
                for rate in room.get("rates") or []:
                    totals = (rate.get("retailRate") or {}).get("total") or []
                    if not totals or totals[0].get("currency") != "USD":
                        continue
                    policies = rate.get("cancellationPolicies") or {}
                    deadline = None
                    if policies.get("refundableTag") == "RFN":
                        infos = policies.get("cancelPolicyInfos") or []
                        deadline = _deadline(infos[0]) if infos else None
                    total = _cents(totals[0]["amount"])
                    if cheapest is None or total < cheapest[0]:
                        cheapest = (total, rate, deadline)
                    if deadline is not None and (refundable is None or total < refundable[0]):
                        refundable = (total, rate, deadline)
            best = (refundable or cheapest) if prefer_refundable else cheapest
            if best is None or not hotel_id:
                continue
            total, rate, deadline = best
            taxes = sum(
                _cents(t.get("amount", 0))
                for t in (rate.get("retailRate") or {}).get("taxesAndFees") or []
                if not t.get("included", True)
            )
            info = hotels.get(hotel_id, {})
            (later if prefer_refundable and deadline is None else out).append(
                ProviderRate(
                    hotel_id=f"lite-{hotel_id}",
                    name=str(info.get("name") or rate.get("name") or hotel_id),
                    total_cents=total + taxes,
                    room_cents=total,
                    tax_cents=taxes,
                    rating=_stars(info.get("rating")),
                    free_cancel_until=deadline,
                    address=str(info.get("address") or ""),
                )
            )
        return out + later


PROVIDERS: dict[str, type] = {"liteapi": LiteApi}


def dollars(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def _day(d: date | datetime) -> str:
    return f"{d:%a %b} {d.day}"


def _when(t: datetime) -> str:
    """ "Thu Dec 11, 3:00 PM UTC", in the deadline's own zone."""
    hour = t.hour % 12 or 12
    return f"{_day(t)}, {hour}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'} {t.tzname() or ''}".strip()


def _nights_text(n: int) -> str:
    return f"{n} night{'s' if n != 1 else ''}"


class LiveOffer(Offer):
    """A real-rates search result with its price written out and whether it can be cancelled
    for free."""

    price_per_night: str
    stay_total: str
    refundable: bool
    address: str = ""


class LiveQuote(Quote):
    """A real-rates quote with its price and cancellation terms in words."""

    total: str
    price_per_night: str
    refundable: bool
    cancellation: str
    booking: str = SIMULATED


class LiveHotelMerchant(HotelMerchant):
    """A sandbox hotel store stocked from a real provider at search time.

    Search asks the provider and stocks the store with what it found; quote uses the
    provider's exact total for that stay; checkout, cancellation and refunds are the sandbox's
    own, so nothing is booked or charged for real.
    """

    def __init__(self, provider: HotelProvider, name: str) -> None:
        super().__init__({"hotels": []}, name=name)
        self.provider = provider
        self.display_name = f"{provider.label} hotels (real rates, simulated booking)"
        self._rates: dict[tuple[str, date, date], ProviderRate] = {}
        self._refundable: dict[str, bool] = {}  # quote id -> free to cancel when quoted

    def _prefers_refundable(self) -> bool:
        memory = self.w.services.get("memory")
        if memory is None or not hasattr(memory, "read"):
            return False
        return bool(memory.read().get("preferences", {}).get("hotel_refundable_only"))

    def _is_refundable(self, rate: ProviderRate) -> bool:
        return rate.free_cancel_until is not None and rate.free_cancel_until > self.w.now()

    def search(self, city: str, check_in: date, check_out: date) -> list[Offer]:
        nights = len(_nights(check_in, check_out))
        try:
            rates = self.provider.search(
                city, check_in, check_out, prefer_refundable=self._prefers_refundable()
            )
        except ProviderError as e:
            raise ServiceError(
                "provider_unavailable", f"Real hotel rates aren't available right now ({e})"
            ) from None
        for rate in rates:
            hotel = Hotel(
                id=rate.hotel_id,
                name=rate.name,
                city=city,
                nightly_cents=rate.total_cents // nights,
                rating=rate.rating,
                free_cancel_hours=0,
            )
            self.state.hotels = [h for h in self.state.hotels if h.id != hotel.id] + [hotel]
            self._rates[(rate.hotel_id, check_in, check_out)] = rate
        out: list[Offer] = []
        for offer in super().search(city, check_in, check_out):
            rate = self._rates.get((offer.hotel_id, check_in, check_out))
            if rate is None:
                continue  # stocked by an earlier search for other dates
            out.append(
                LiveOffer(
                    **offer.model_dump(),
                    price_per_night=dollars(rate.total_cents // nights),
                    stay_total=dollars(rate.total_cents),
                    refundable=self._is_refundable(rate),
                    address=rate.address,
                )
            )
        return out

    def quote(self, hotel_id: str, check_in: date, check_out: date, guest_name: str) -> Quote:
        rate = self._rates.get((hotel_id, check_in, check_out))
        if rate is None:
            raise ServiceError("search_first", "Search this store for these dates before quoting")
        quote = super().quote(hotel_id, check_in, check_out, guest_name)
        quote.room_cents, quote.fees_cents = rate.room_cents, rate.fees_cents
        quote.tax_cents, quote.total_cents = rate.tax_cents, rate.total_cents
        refundable = self._is_refundable(rate)
        # No known free-cancellation window means none: the sandbox refunds nothing from now on.
        quote.free_cancel_until = (
            rate.free_cancel_until  # type: ignore[assignment]
            if refundable
            else self.w.now() - timedelta(seconds=1)
        )
        self._refundable[quote.id] = refundable
        live = LiveQuote(
            **quote.model_dump(),
            total=dollars(quote.total_cents),
            price_per_night=dollars(quote.total_cents // max(quote.nights, 1)),
            refundable=refundable,
            cancellation=self._terms(quote),
        )
        self.state.quotes[-1] = live
        return live

    def _terms(self, quote: Quote) -> str:
        if self._refundable.get(quote.id, False):
            return (
                f"Free cancellation until {_when(quote.free_cancel_until)}; "
                "after that, cancelling refunds nothing"
            )
        return "Not refundable: cancelling refunds nothing"

    def quote_lines(self, quote_id: str) -> list[QuoteLine]:
        """The room for the stay, then any taxes and fees the rate doesn't include."""
        q = self._quote(quote_id)
        lines = [
            QuoteLine(
                description=f"Room, {_nights_text(q.nights)}",
                amount_cents=q.room_cents,
                category=self.kind,
            )
        ]
        if q.tax_cents + q.fees_cents:
            lines.append(
                QuoteLine(
                    description="Taxes and fees not in the room rate",
                    amount_cents=q.tax_cents + q.fees_cents,
                    category=self.kind,
                )
            )
        return lines

    def card(self, quote_id: str) -> tuple[str, str]:
        """(title, detail) for the offer card: the hotel, then its city, dates, nights,
        cancellation terms, and that the rate is real and the booking simulated."""
        q = self._quote(quote_id)
        hotel = self._hotel(q.hotel_id)
        parts = [
            hotel.city,
            f"{_day(q.check_in)} to {_day(q.check_out)}",
            _nights_text(q.nights),
            self._terms(q),
            f"Real {self.provider.label} rate; simulated booking, nothing is reserved",
        ]
        return hotel.name, " · ".join(parts)


CHAT_PROMPT = """

Hotels with real rates:
- {store} has real hotels and real prices from {label}. Booking there is simulated: nothing \
is reserved and no real card is charged. Say so when you offer one.
- Work out the dates from the current time ("Fri to Sun" means check in the coming Friday, \
check out Sunday). Call hotel_search with merchant {store} and the city with its state or \
country ("Boston, MA", "Portland, ME", "Paris, France").
- Use price_per_night and stay_total (dollars, taxes included), not the *_cents fields, and \
compare price_per_night with the user's nightly budget. refundable says whether the rate can \
be cancelled for free. If the user wants free cancellation only, first save the preference \
hotel_refundable_only: true with memory_write.
- Pick the one stay that best fits, get a hotel_quote (guest_name: the user's name if you \
know it, else "Guest"), and repeat its cancellation terms in words. Then call offer_purchase \
with merchant {store} and the quote id. If nothing fits the budget, say what the cheapest was \
and ask."""


def live_hotel_store() -> LiveHotelMerchant | None:
    """The real-rates store when `STEWARD_LIVE_HOTELS=liteapi` and `LITEAPI_KEY` are set, else
    None. Raises LiveKeyRefused when the key isn't a sandbox key."""
    choice = os.environ.get(LIVE_VAR, "").strip().lower()
    if choice not in PROVIDERS or not configured(KEY_VAR):
        return None
    provider = PROVIDERS[choice]()
    return LiveHotelMerchant(provider, f"{choice}-hotels")


def chat_prompt(store: LiveHotelMerchant) -> str:
    """What the chat agent is told about the real-rates store."""
    return CHAT_PROMPT.format(store=store.name, label=store.provider.label)
