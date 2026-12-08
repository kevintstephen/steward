"""SearchAPI.io, against hand-made fixtures and a fake HTTP GET. No key, no network."""

import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from steward.sandbox.world import ServiceError
from steward.shopping.live import searchapi
from steward.shopping.live.http import Response
from steward.shopping.live.models import make_offer_id
from steward.shopping.live.search import read_web_token
from steward.shopping.live.searchapi import SearchApiSearch, parse_shopping

FIXTURES = Path(__file__).parent / "fixtures" / "shopping"
KEY = "searchapi-test-secret-9012"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


class FakeSearchApi:
    """Answers by engine from the hand-made fixtures (or `body`), recording each request."""

    def __init__(self, status=200, body=None):
        self.calls = []
        self.status = status
        self.body = body

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        engine = parse_qs(urlparse(url).query)["engine"][0]
        body = self.body
        if body is None:
            body = fixture(
                "searchapi_google_shopping_handmade.json"
                if engine == "google_shopping"
                else "searchapi_google_handmade.json"
            )
            body["search_metadata"] = {"note": f"echo {KEY}"}  # a key in a response gets scrubbed
        return Response(self.status, url, json.dumps(body).encode())


def clock():
    return datetime(2026, 12, 8, 18, tzinfo=UTC)


def client(tmp_path, fetch=None):
    fetch = fetch or FakeSearchApi()
    return SearchApiSearch(KEY, fetch=fetch, cache_dir=tmp_path, clock=clock), fetch


def test_listings_parse_prices_links_ads_and_drop_duplicates_and_priceless_ones():
    hits = parse_shopping(fixture("searchapi_google_shopping_handmade.json"))
    assert [h.listing.title for h in hits] == [
        "Sponsored Merino Sock",
        "Trail Merino Crew Sock 3-Pack",
        "Woolly Merino Crew Socks",
        "Basic Merino Crew Sock",
    ]
    ad, trail, woolly, basic = hits
    assert ad.listing.sponsored and not trail.listing.sponsored
    assert trail.listing.url == "https://trailsocks.example/products/merino-crew-3pk"
    assert trail.listing.price_cents == 3900 and trail.listing.review_count == 812
    assert trail.offers_token == ""
    # Google's product page isn't a store link: kept as the product link, with a web token.
    assert woolly.listing.url == "" and woolly.product_link.startswith("https://www.google.com/")
    assert read_web_token(woolly.offers_token) == ("Woolly Merino Crew Socks", "Woolly Goods")
    assert woolly.listing.review_count == 2100 and woolly.listing.price_cents == 1800
    assert woolly.listing.snippet == "Free delivery over $50; Midweight"
    assert woolly.listing.offer_id == make_offer_id("Woolly Goods", "1111")
    # A product_link that is the store's own page is the store link.
    assert basic.listing.url == "https://basics.example/products/merino-crew?variant=42"
    assert basic.listing.review_count == 1204 and basic.listing.price_cents == 1250


def test_malformed_responses_are_no_listings():
    assert parse_shopping({}) == []
    assert parse_shopping({"shopping_results": "oops"}) == []
    assert parse_shopping({"shopping_results": [None, 3, {"price": "$5"}]}) == []


def test_a_search_sends_the_key_in_a_header_only_and_is_cached_without_it(tmp_path):
    c, fetch = client(tmp_path)
    first = c.search("Merino  Wool crew socks")
    again = c.search("merino wool crew socks")
    assert [h.listing.offer_id for h in first] == [h.listing.offer_id for h in again]
    assert len(fetch.calls) == 1 and c.billed == 1
    url, headers = fetch.calls[0]
    assert url.startswith("https://www.searchapi.io/api/v1/search?")
    assert parse_qs(urlparse(url).query) == {
        "engine": ["google_shopping"],
        "q": ["Merino Wool crew socks"],
        "gl": ["us"],
        "hl": ["en"],
    }
    assert headers["Authorization"] == f"Bearer {KEY}" and KEY not in url
    saved = list(tmp_path.rglob("*.json"))
    assert len(saved) == 1 and saved[0].parent.parent.name == "searchapi"
    assert KEY not in saved[0].read_text()
    usage = (tmp_path / "searchapi" / "usage.jsonl").read_text()
    assert len(usage.splitlines()) == 1 and KEY not in usage


def test_offers_find_the_stores_own_page_with_one_web_search(tmp_path):
    c, fetch = client(tmp_path)
    woolly = c.search("merino wool crew socks")[2]
    assert c.handles(woolly.offers_token) and not c.handles("tok-1111")
    [offer] = c.offers(woolly.offers_token)
    assert offer.store == "Woolly Goods"
    assert offer.url == "https://www.woollygoods.example/products/merino-crew"
    query = parse_qs(urlparse(fetch.calls[1][0]).query)
    assert query["engine"] == ["google"] and query["q"] == ["Woolly Merino Crew Socks Woolly Goods"]
    assert c.billed == 2 and not c.would_bill(c.offers_request(woolly.offers_token))
    assert c.offers("tok-1111") == [] and len(fetch.calls) == 2


def test_the_record_hook_sees_every_answer_without_the_key(tmp_path):
    c, _ = client(tmp_path)
    seen = []
    c.record = lambda request, response: seen.append((request, response))
    c.search("socks")
    c.search("socks")
    assert len(seen) == 2 and KEY not in json.dumps(seen)


@pytest.mark.parametrize(
    "status, body, code",
    [
        (401, {"error": "Invalid API key."}, "bad_key"),
        (403, {"error": "Forbidden"}, "bad_key"),
        (429, {"error": "Too many requests"}, "rate_limited"),
        (429, {"error": "You have used all searches in your plan."}, "search_quota"),
        (402, {"error": "Not enough credits"}, "search_quota"),
        (400, {"error": f"Bad query for key {KEY}"}, "search_failed"),
        (500, {}, "search_failed"),
        (200, {"error": "Something broke"}, "search_failed"),
    ],
)
def test_errors_say_what_happened_and_never_the_key(tmp_path, status, body, code):
    c, _ = client(tmp_path, FakeSearchApi(status, body))
    with pytest.raises(ServiceError) as e:
        c.search("socks")
    assert e.value.code == code and c.billed == 0
    assert KEY not in str(e.value) and KEY not in e.value.message


def test_no_results_is_an_empty_list(tmp_path):
    body = {"error": "Google hasn't returned any results for this query."}
    c, _ = client(tmp_path, FakeSearchApi(200, body))
    assert c.search("zzzz no such sock") == []


def test_no_key_no_client(monkeypatch):
    monkeypatch.delenv("SEARCHAPI_API_KEY", raising=False)
    assert SearchApiSearch.from_env() is None
    with pytest.raises(ValueError):
        SearchApiSearch("")
    with pytest.raises(SystemExit):
        searchapi.main(["socks"])
