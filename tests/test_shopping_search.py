import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from steward.sandbox.world import ServiceError
from steward.shopping.live.http import Response
from steward.shopping.live.models import price_cents
from steward.shopping.live.search import (
    SerpApiSearch,
    main,
    parse_offers,
    parse_shopping,
    store_link,
)

FIXTURES = Path(__file__).parent / "fixtures" / "shopping"
KEY = "sk-test-secret-1234"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


class FakeSerpApi:
    """Answers by engine from the fixtures, recording each URL it was asked for."""

    def __init__(self, status=200, body=None):
        self.urls = []
        self.status = status
        self.body = body

    def __call__(self, url, headers):
        self.urls.append(url)
        engine = parse_qs(urlparse(url).query)["engine"][0]
        body = self.body
        if body is None:
            body = fixture(
                "serpapi_google_shopping.json"
                if engine == "google_shopping"
                else "serpapi_immersive_product.json"
            )
            body["search_metadata"] = {"note": f"echo {KEY}"}  # a key in a response gets scrubbed
        return Response(self.status, url, json.dumps(body).encode())


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 7, 18, tzinfo=UTC)

    def __call__(self):
        return self.now


def client(tmp_path, **kwargs):
    fetch = kwargs.pop("fetch", FakeSerpApi())
    clock = kwargs.pop("clock", Clock())
    return SerpApiSearch(KEY, fetch=fetch, cache_dir=tmp_path, clock=clock, **kwargs), fetch, clock


def test_listings_mark_ads_unwrap_google_links_and_drop_duplicates_and_priceless_ones():
    hits = parse_shopping(fixture("serpapi_google_shopping.json"))
    titles = [h.listing.title for h in hits]
    # "Hiking Sock Sampler" says "Price varies": a listing needs a price, so it's left out.
    assert titles == [
        "Trail Merino Crew Sock 3-Pack",
        "Woolly Merino Crew Socks",
        "Basic Merino Crew Sock",
    ]
    ad, woolly, basic = hits
    assert ad.listing.sponsored and not woolly.listing.sponsored
    assert ad.listing.url == "https://trailsocks.example/products/merino-crew-3pk"
    assert woolly.listing.url == "" and woolly.offers_token == "tok-1111"
    assert woolly.listing.review_count == 2100 and woolly.listing.price_cents == 1800
    assert woolly.listing.snippet.startswith("Free delivery over $50")
    assert basic.listing.url == "https://basics.example/products/merino-crew?variant=42"
    assert basic.listing.price_cents == 1250


def test_offers_keep_only_links_to_stores():
    offers = parse_offers(fixture("serpapi_immersive_product.json"))
    assert [(o.store, o.url) for o in offers] == [
        ("Woolly Goods", "https://woollygoods.example/products/merino-crew"),
        ("Big Outdoor", "https://bigoutdoor.example/p/woolly-merino-crew"),
    ]
    assert offers[1].price_cents == 1995 and offers[1].total_cents == 2173


@pytest.mark.parametrize(
    "link, expected",
    [
        ("https://shop.example/p/1", "https://shop.example/p/1"),
        ("https://www.google.com/url?q=https://shop.example/p/1&sa=U", "https://shop.example/p/1"),
        ("https://www.google.com/shopping/product/1", ""),
        ("https://google.co.uk/aclk?x=1", ""),
        ("javascript:alert(1)", ""),
        ("", ""),
    ],
)
def test_store_links(link, expected):
    assert store_link(link) == expected


@pytest.mark.parametrize(
    "value, cents",
    [
        (18.0, 1800),
        (19.95, 1995),
        ("$1,299.99", 129999),
        ("From $12", 1200),
        ("$10 - $20", 1000),
        ("Price varies", None),
        ("€19,95", None),
        (True, None),
        (None, None),
    ],
)
def test_prices(value, cents):
    assert price_cents(value) == cents


def test_a_search_is_billed_once_a_day_and_cached_without_the_key(tmp_path):
    c, fetch, clock = client(tmp_path)
    first = c.search("merino wool crew socks")
    again = c.search("merino wool crew socks")
    assert [h.listing.offer_id for h in first] == [h.listing.offer_id for h in again]
    assert len(fetch.urls) == 1 and c.billed == 1
    query = parse_qs(urlparse(fetch.urls[0]).query)
    assert query["engine"] == ["google_shopping"] and query["api_key"] == [KEY]
    saved = list(tmp_path.rglob("*.json"))
    assert len(saved) == 1 and KEY not in saved[0].read_text()
    usage = (tmp_path / "serpapi" / "usage.jsonl").read_text().splitlines()
    assert len(usage) == 1 and KEY not in usage[0]
    clock.now += timedelta(days=1)
    c.search("merino wool crew socks")
    assert len(fetch.urls) == 2


def test_offers_use_the_listing_token(tmp_path):
    c, fetch, _ = client(tmp_path)
    offers = c.offers("tok-1111")
    query = parse_qs(urlparse(fetch.urls[0]).query)
    assert query["engine"] == ["google_immersive_product"] and query["page_token"] == ["tok-1111"]
    assert offers[0].store == "Woolly Goods"


def test_no_results_is_an_empty_list_not_an_error(tmp_path):
    fetch = FakeSerpApi(body={"error": "Google hasn't returned any results for this query."})
    c, _, _ = client(tmp_path, fetch=fetch)
    assert c.search("zzqx nothing") == []


@pytest.mark.parametrize(
    "status, body, code",
    [
        (401, {"error": "Invalid API key."}, "bad_key"),
        (429, {"error": "Too many requests."}, "rate_limited"),
        (200, {"error": "Something else went wrong."}, "search_failed"),
        (500, {}, "search_failed"),
    ],
)
def test_errors_say_what_happened(tmp_path, status, body, code):
    c, _, _ = client(tmp_path, fetch=FakeSerpApi(status, body))
    with pytest.raises(ServiceError) as e:
        c.search("socks")
    assert e.value.code == code and c.billed == 0


def test_no_key_no_client(monkeypatch):
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    assert SerpApiSearch.from_env() is None
    with pytest.raises(ValueError):
        SerpApiSearch("")
    with pytest.raises(SystemExit):
        main(["socks"])


def test_a_damaged_cache_file_is_searched_again(tmp_path):
    c, fetch, _ = client(tmp_path)
    c.search("merino wool crew socks")
    saved = next(tmp_path.rglob("google_shopping-*.json"))
    saved.write_text('{"response": ')  # cut off mid-write
    assert c.search("merino wool crew socks")
    assert len(fetch.urls) == 2 and json.loads(saved.read_text())["response"]


def test_the_same_words_in_other_case_or_spacing_are_one_search(tmp_path):
    c, fetch, _ = client(tmp_path)
    c.search("Merino  Wool crew socks")
    c.search("merino wool crew socks")
    assert len(fetch.urls) == 1


@pytest.mark.parametrize(
    "value, cents",
    [
        ("Pack of 3 - $12.99", 1299),
        ("2 for $20", 2000),
        ("US$29.99", 2999),
        ("C$29.99", None),
        ("AU$15", None),
    ],
)
def test_prices_prefer_the_dollar_amount(value, cents):
    assert price_cents(value) == cents


@pytest.mark.parametrize(
    "host, blocked",
    [
        ("shop.example", False),
        ("93.184.216.34", False),
        ("127.0.0.1", True),
        ("localhost", True),
        ("::1", True),
        ("192.168.1.10", True),
        ("100.64.0.1", True),
        ("printer.local", True),
    ],
)
def test_hosts_that_are_never_fetched(host, blocked):
    from steward.shopping.live.http import blocked_host

    assert (blocked_host(host) is not None) is blocked
