"""Cities as exact places (integrations/places.py): only cities are offered, with their state
or country, and a hotel search for a picked label asks for that exact place. No network: the
place search answers from tests/fixtures/liteapi/places.json."""

from __future__ import annotations

from datetime import date
from typing import Any

from test_integrations import KEY, lite, no_network  # noqa: F401 - pytest fixtures

from steward.integrations import hotels, places

STAY = (date(2026, 12, 14), date(2026, 12, 16))


def place_requests(fake) -> list[dict[str, Any]]:
    return [s for s in fake.sent if s["path"].endswith("/data/places")]


def test_only_cities_are_offered_with_their_state_or_country(lite):  # noqa: F811
    found = places.places().search("Portl")
    assert [(p.label, p.id) for p in found] == [("Portland, OR", "p-or"), ("Portland, ME", "p-me")]
    labels = [p.label for p in places.places().search("Par")]
    assert labels == ["Paris, France", "London, ON, Canada", "Tokyo, Japan", "Palo Alto, CA"]
    (zip_code,) = [p for p in places.places().search("94305") if p.id == "p-94305"]
    assert zip_code.detail == "Postal code 94305"
    assert places.places().search("P") == [] and len(place_requests(lite)) == 3  # too short


def test_the_key_is_sent_in_a_header_never_in_the_url(lite):  # noqa: F811
    places.places().search("Portland")
    (sent,) = place_requests(lite)
    assert sent["method"] == "GET" and sent["query"] == {"textQuery": "Portland"}
    assert KEY not in sent["url"] and sent["key"] == KEY


def test_a_picked_label_resolves_to_its_exact_place(lite):  # noqa: F811
    assert places.places().resolve("Portland, ME") == "p-me"
    assert places.places().resolve("portland, or") == "p-or"
    assert places.places().resolve("Chicago") is None  # a bare name keeps the name search
    assert places.places().resolve("Springfield, ZZ") is None
    asked = len(place_requests(lite))
    assert places.places().resolve("Portland, ME") == "p-me" and len(place_requests(lite)) == asked


def test_a_hotel_search_asks_for_the_exact_portland(lite):  # noqa: F811
    hotels.LiteApi().raw_search("Portland, ME", *STAY)
    hotels.LiteApi().raw_search("Portland", *STAY)
    exact, by_name = [s["json"] for s in lite.rate_requests()]
    assert exact["placeId"] == "p-me" and "cityName" not in exact
    assert (by_name["cityName"], by_name["countryCode"]) == ("Portland", "US")


def test_a_lookup_that_fails_falls_back_to_the_name(lite):  # noqa: F811
    lite.fail = (503, "down")
    assert places.Places().resolve("Portland, ME") is None


def test_a_label_without_a_usable_city_is_dropped():
    assert places.label_of({"placeId": "x", "displayName": "", "types": ["locality"]}) is None
    assert places.label_of({"placeId": "x", "displayName": "1", "types": ["postal_code"]}) is None
