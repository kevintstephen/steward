"""Real hotel rates (src/steward/integrations/): off without the opt-in and a key, sandbox keys
only, errors without secrets, the LiteAPI mapping, and the live store booking in the sandbox.

No network: `urlopen` is replaced for every test here, and providers answer from the JSON
files in tests/fixtures/liteapi/, shaped like LiteAPI's sandbox replies (names, prices and
place ids are made up).
"""

from __future__ import annotations

import io
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Self
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlsplit

import pytest

from steward.commerce.gateway import ApprovalRequest, CommerceGateway
from steward.commerce.mandate import Mandate, MandateEngine
from steward.commerce.vault import Vault
from steward.integrations import base, hotels, places
from steward.integrations.base import LiveKeyRefused, NotConfigured, ProviderError
from steward.sandbox import ServiceError, World
from steward.sandbox.services import Memory

FIXTURES = Path(__file__).parent / "fixtures" / "liteapi"
KEY = "sand_0000-secret-value-for-tests"
NOW = datetime(2026, 12, 8, 19, tzinfo=UTC)  # a Tuesday
WEEKEND = (date(2026, 12, 11), date(2026, 12, 13))  # Fri to Sun
STORE = "liteapi-hotels"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


class FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class FakeLiteApi:
    """Stands in for `urlopen`: answers LiteAPI's rates and places paths from the fixtures and
    records every request."""

    def __init__(self, rates: str = "rates_boston.json") -> None:
        self.rates = fixture(rates)
        self.places = fixture("places.json")
        self.sent: list[dict[str, Any]] = []
        self.fail: tuple[int, str] | None = None

    def __call__(self, request: Any, timeout: float | None = None) -> FakeResponse:
        url = request.full_url
        parts = urlsplit(url)
        self.sent.append(
            {
                "method": request.get_method(),
                "url": url,
                "path": parts.path,
                "query": dict(parse_qsl(parts.query)),
                "key": request.get_header("X-api-key"),
                "content_type": request.get_header("Content-type"),
                "json": json.loads(request.data) if request.data else None,
            }
        )
        if self.fail is not None:
            status, text = self.fail
            raise HTTPError(url, status, "error", None, io.BytesIO(text.encode()))  # type: ignore[arg-type]
        if parts.path.endswith("/hotels/rates"):
            return FakeResponse(json.dumps(self.rates).encode())
        if parts.path.endswith("/data/places"):
            query = self.sent[-1]["query"]["textQuery"].casefold()
            key = next((k for k in ("portland", "boston") if k.startswith(query[:5])), "others")
            return FakeResponse(json.dumps(self.places[key]).encode())
        raise AssertionError(f"unexpected request to {parts.path}")

    def rate_requests(self) -> list[dict[str, Any]]:
        return [s for s in self.sent if s["path"].endswith("/hotels/rates")]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No test here reaches the network, and none starts with the opt-in or a key set."""

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a test tried to reach the network")

    monkeypatch.setattr(base, "urlopen", refuse)
    monkeypatch.delenv("LITEAPI_KEY", raising=False)
    monkeypatch.delenv("STEWARD_LIVE_HOTELS", raising=False)
    monkeypatch.setattr(places, "_shared", places.Places())


@pytest.fixture
def lite(monkeypatch) -> FakeLiteApi:
    monkeypatch.setenv("LITEAPI_KEY", KEY)
    fake = FakeLiteApi()
    monkeypatch.setattr(base, "urlopen", fake)
    return fake


def live_world(start: datetime = NOW) -> tuple[World, CommerceGateway, hotels.LiveHotelMerchant]:
    world = World(start)
    store = hotels.LiveHotelMerchant(hotels.LiteApi(), STORE)
    world.register(store)
    mandate = Mandate(
        budget_cents=200_000, approval_threshold_cents=50_000, approved_merchants={STORE}
    )
    gateway = CommerceGateway(world, MandateEngine(mandate), Vault(), lambda request: False)
    return world, gateway, store


def buy(gateway: CommerceGateway, quote_id: str, total: int) -> Any:
    said_yes = ApprovalRequest(
        merchant=STORE, quote_id=quote_id, amount_cents=total, reason="you clicked Buy"
    )
    return gateway.checkout(STORE, quote_id, approved=said_yes)


# --- Off by default, sandbox keys only ------------------------------------------------------


def test_without_the_opt_in_and_a_key_there_is_no_live_store(monkeypatch):
    assert hotels.live_hotel_store() is None
    monkeypatch.setenv("STEWARD_LIVE_HOTELS", "liteapi")
    assert hotels.live_hotel_store() is None  # no key
    monkeypatch.setenv("LITEAPI_KEY", KEY)
    monkeypatch.setenv("STEWARD_LIVE_HOTELS", "hotelbeds")
    assert hotels.live_hotel_store() is None  # not a provider here
    monkeypatch.delenv("STEWARD_LIVE_HOTELS")
    assert hotels.live_hotel_store() is None  # a key alone turns nothing on


def test_the_opt_in_with_a_sandbox_key_makes_the_store(lite, monkeypatch):
    monkeypatch.setenv("STEWARD_LIVE_HOTELS", " LiteAPI ")
    store = hotels.live_hotel_store()
    assert isinstance(store, hotels.LiveHotelMerchant) and store.name == STORE
    assert store.kind == "hotel" and "simulated" in store.display_name
    assert lite.sent == []  # making the store calls nobody


@pytest.mark.parametrize("key", ["prod_1234-live-key-value", "1234-no-prefix", "sandbox_typo"])
def test_a_live_key_is_refused_without_repeating_it(monkeypatch, key):
    monkeypatch.setenv("LITEAPI_KEY", key)
    monkeypatch.setenv("STEWARD_LIVE_HOTELS", "liteapi")
    with pytest.raises(LiveKeyRefused) as caught:
        hotels.live_hotel_store()
    assert "LITEAPI_KEY" in str(caught.value) and key not in str(caught.value)
    with pytest.raises(LiveKeyRefused):
        hotels.LiteApi()
    with pytest.raises(LiveKeyRefused):
        places.Places().search("Portland")


def test_a_missing_key_names_the_variable():
    with pytest.raises(NotConfigured, match="LITEAPI_KEY is not set"):
        hotels.LiteApi()
    assert places.places().search("Portland") == []  # no key: no lookups, no error


# --- Errors without secrets -------------------------------------------------------------------


def test_a_provider_error_names_the_host_and_status_never_the_key(lite):
    lite.fail = (401, f'{{"error": "invalid key {KEY}"}}\n')
    with pytest.raises(ProviderError) as caught:
        places.Places().search("Portland")
    message = str(caught.value)
    assert message.startswith("api.liteapi.travel said 401")
    assert KEY not in message and "textQuery" not in message and "/v3.0" not in message
    assert "[redacted]" in message


def test_an_unreachable_provider_names_the_host_only(monkeypatch):
    monkeypatch.setenv("LITEAPI_KEY", KEY)

    def down(request: Any, timeout: float | None = None) -> None:
        raise URLError(f"connection refused for {request.full_url}")

    monkeypatch.setattr(base, "urlopen", down)
    with pytest.raises(ProviderError) as caught:
        hotels.LiteApi().search("Boston", *WEEKEND)
    assert str(caught.value) == "couldn't reach api.liteapi.travel: URLError"


def test_a_failed_search_tells_the_agent_why_without_the_key(lite):
    _, _, store = live_world()
    lite.fail = (503, f"upstream timeout; key={KEY}")
    with pytest.raises(ServiceError) as caught:
        store.search("Boston", *WEEKEND)
    assert caught.value.code == "provider_unavailable"
    assert "503" in caught.value.message and KEY not in caught.value.message


def test_an_empty_or_non_json_reply_comes_back_as_is(monkeypatch):
    monkeypatch.setattr(base, "urlopen", lambda request, timeout=None: FakeResponse(b""))
    assert base.call("GET", "https://api.example.test/x") is None
    monkeypatch.setattr(base, "urlopen", lambda request, timeout=None: FakeResponse(b"plain"))
    assert base.call("GET", "https://api.example.test/x") == "plain"


# --- The rates request and its mapping --------------------------------------------------------


def test_the_rates_request_posts_json_with_the_key_in_a_header(lite):
    hotels.LiteApi().raw_search("NYC", date(2026, 12, 14), date(2026, 12, 16))
    (sent,) = lite.rate_requests()
    assert sent["method"] == "POST" and sent["content_type"] == "application/json"
    assert sent["key"] == KEY and KEY not in sent["url"]
    body = sent["json"]
    assert (body["cityName"], body["countryCode"]) == ("New York", "US")
    assert (body["checkin"], body["checkout"], body["currency"]) == (
        "2026-12-14",
        "2026-12-16",
        "USD",
    )
    assert "placeId" not in body


def test_liteapi_rates_map_to_the_cheapest_usd_rate_per_hotel():
    (rate,) = hotels.LiteApi.map_rates(fixture("rates_midtown.json"))
    assert rate.hotel_id == "lite-lp1" and rate.name == "Real Midtown Hotel"
    assert rate.rating == 4.4 and rate.address == "1 W 45th St"  # out of 10, shown out of 5
    assert rate.total_cents == 55_000 and rate.room_cents == 55_000  # the Queen rate, no extra tax
    assert hotels.LiteApi.map_rates({}) == [] and hotels.LiteApi.map_rates(None) == []


def test_refundable_rates_keep_their_deadline_and_are_chosen_when_asked():
    """LiteAPI sends the deadline as a plain time with its zone in a separate field."""
    data = fixture("rates_refundable_mix.json")
    cheapest = {r.hotel_id: r for r in hotels.LiteApi.map_rates(data)}
    assert cheapest["lite-h1"].total_cents == 28_000
    assert cheapest["lite-h1"].free_cancel_until is None
    refundable = hotels.LiteApi.map_rates(data, prefer_refundable=True)
    # h2 has no refundable rate: kept, marked not refundable, after the ones that are.
    assert [r.hotel_id for r in refundable] == ["lite-h1", "lite-h2"]
    assert refundable[1].free_cancel_until is None
    assert refundable[0].total_cents == 30_300
    assert refundable[0].free_cancel_until == datetime(2026, 12, 7, 10, tzinfo=UTC)


def test_taxes_the_rate_leaves_out_are_added_to_the_total():
    rates = {r.hotel_id: r for r in hotels.LiteApi.map_rates(fixture("rates_boston.json"))}
    harbor = rates["lite-bos-harbor"]
    # $62.70 not included is added; the $30 already included isn't counted twice.
    assert (harbor.room_cents, harbor.tax_cents, harbor.total_cents) == (41_800, 6_270, 48_070)


def test_a_name_search_finds_the_city_and_its_country():
    assert hotels._where("Chicago") == ("Chicago", "US")
    assert hotels._where("Austin, TX") == ("Austin", "US")
    assert hotels._where("Paris, FR") == ("Paris", "FR")
    assert hotels._where("new york city") == ("New York", "US")
    with pytest.raises(ServiceError, match="city name"):
        hotels._where(", MA")


# --- The live store: real rates, sandbox booking -----------------------------------------------


def test_search_gives_dollars_and_keeps_non_refundable_rates_marked(lite):
    _, _, store = live_world()
    offers = {o.hotel_id: o for o in store.search("Boston, MA", *WEEKEND)}
    assert set(offers) == {"lite-bos-harbor", "lite-bos-backbay", "lite-bos-southie"}
    harbor, southie = offers["lite-bos-harbor"], offers["lite-bos-southie"]
    assert (harbor.price_per_night, harbor.stay_total, harbor.refundable) == (
        "$240.35",
        "$480.70",
        True,
    )
    assert (southie.price_per_night, southie.refundable) == ("$178.00", False)
    assert harbor.address == "70 Rowes Wharf" and harbor.rating == 4.2
    # "Boston, MA" searched LiteAPI's exact place, found by a place lookup first.
    (sent,) = lite.rate_requests()
    assert sent["json"]["placeId"] == "p-bos" and "cityName" not in sent["json"]


def test_the_search_result_reaches_the_agent_with_its_dollar_fields(lite):
    from steward.tools.base import Toolbox
    from steward.tools.sandbox_tools import build_toolbox

    world, gateway, _ = live_world()
    world.register(Memory())

    class Nobody:
        def approve(self, request: Any) -> bool:
            return False

        def answer(self, question: str) -> str:
            return ""

    toolbox: Toolbox = build_toolbox(world, gateway, Nobody())  # type: ignore[arg-type]
    outcome = toolbox.call(
        "hotel_search",
        {"merchant": STORE, "city": "Boston", "check_in": "2026-12-11", "check_out": "2026-12-13"},
    )
    found = json.loads(outcome.content)
    assert {"price_per_night", "stay_total", "refundable"} <= set(found[0])


def test_a_quote_has_the_exact_total_and_its_terms_in_words(lite):
    _, _, store = live_world()
    store.search("Boston", *WEEKEND)
    quote = store.quote("lite-bos-harbor", *WEEKEND, "Sam")
    assert (quote.room_cents, quote.tax_cents, quote.total_cents) == (41_800, 6_270, 48_070)
    assert (quote.total, quote.price_per_night, quote.refundable) == ("$480.70", "$240.35", True)
    assert quote.cancellation == (
        "Free cancellation until Wed Dec 9, 11:59 PM UTC; after that, cancelling refunds nothing"
    )
    assert "Simulated booking" in quote.booking
    lines = store.quote_lines(quote.id)
    assert [(x.description, x.amount_cents) for x in lines] == [
        ("Room, 2 nights", 41_800),
        ("Taxes and fees not in the room rate", 6_270),
    ]
    assert sum(x.amount_cents for x in lines) == store.quote_amount(quote.id)
    title, detail = store.card(quote.id)
    assert title == "Harborview Inn"
    assert detail.startswith("Boston · Fri Dec 11 to Sun Dec 13 · 2 nights · Free cancellation")
    assert detail.endswith("Real LiteAPI rate; simulated booking, nothing is reserved")


def test_a_non_refundable_quote_says_so_and_cancelling_refunds_nothing(lite):
    world, gateway, store = live_world()
    store.search("Boston", *WEEKEND)
    quote = store.quote("lite-bos-southie", *WEEKEND, "Sam")
    assert quote.refundable is False
    assert quote.cancellation == "Not refundable: cancelling refunds nothing"
    assert len(store.quote_lines(quote.id)) == 1  # no taxes left out: one line
    assert "Not refundable" in store.card(quote.id)[1]
    booking = buy(gateway, quote.id, quote.total_cents)
    assert store.cancel(booking.id).refunded_cents == 0
    assert [e.topic for e in world.bus.log if e.topic.startswith("payment.")] == [
        "payment.captured"
    ]


def test_a_live_store_books_in_the_sandbox_for_the_providers_exact_total(lite):
    world, gateway, store = live_world()
    with pytest.raises(ServiceError, match="Search this store"):
        store.quote("lite-bos-harbor", *WEEKEND, "Sam")
    store.search("Boston", *WEEKEND)
    quote = store.quote("lite-bos-harbor", *WEEKEND, "Sam")
    calls_before = len(lite.sent)
    booking = buy(gateway, quote.id, quote.total_cents)
    assert booking.total_cents == 48_070 and store.state.bookings == [booking]
    assert len(lite.sent) == calls_before  # checkout never calls the provider
    (captured,) = [e.payload for e in world.bus.log if e.topic == "payment.captured"]
    assert captured["amount_cents"] == 48_070
    # Cancelled before the deadline, the sandbox refunds it in full.
    world.advance_to(NOW + timedelta(hours=1))
    assert store.cancel(booking.id).refunded_cents == 48_070


def test_a_deadline_already_passed_is_not_refundable(lite):
    world, _, store = live_world()
    world.advance_to(datetime(2026, 12, 10, tzinfo=UTC))  # after the Dec 9 deadline
    (harbor,) = [o for o in store.search("Boston", *WEEKEND) if o.hotel_id == "lite-bos-harbor"]
    assert harbor.refundable is False
    assert store.quote(harbor.hotel_id, *WEEKEND, "Sam").cancellation.startswith("Not refundable")


def test_the_free_cancellation_preference_reaches_the_provider(lite):
    lite.rates = fixture("rates_refundable_mix.json")
    world, _, store = live_world(start=datetime(2026, 12, 1, tzinfo=UTC))
    world.register(Memory({"preferences": {"hotel_refundable_only": True}}))
    offers = store.search("Chicago", date(2026, 12, 14), date(2026, 12, 16))
    assert [(o.hotel_id, o.refundable) for o in offers] == [("lite-h1", True), ("lite-h2", False)]
    assert offers[0].stay_total == "$303.00"


def test_an_earlier_search_for_other_dates_is_not_offered_again(lite):
    _, _, store = live_world()
    store.search("Boston", *WEEKEND)
    lite.rates = {"data": [], "hotels": []}
    assert store.search("Boston", date(2026, 12, 18), date(2026, 12, 20)) == []
