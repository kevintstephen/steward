import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from steward.sandbox.world import ServiceError
from steward.shopping.live import serper
from steward.shopping.live.http import Response
from steward.shopping.live.search import SerpApiSearch, read_web_token, web_token
from steward.shopping.live.serper import SerperSearch, parse_shopping

FIXTURES = Path(__file__).parent / "fixtures" / "shopping"
SERPER_KEY = "serper-test-secret-5678"
SERPAPI_KEY = "sk-test-secret-1234"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


class FakeSerper:
    """Answers each POST with the hand-made fixture for its endpoint (or `body`), recording each
    request."""

    def __init__(self, status=200, body=None, web=None):
        self.calls = []
        self.status = status
        self.body = body
        self.web = web

    def __call__(self, url, headers, data):
        self.calls.append((url, headers, json.loads(data)))
        if url.endswith("/search"):
            body = fixture("serper_search_handmade.json") if self.web is None else self.web
        else:
            body = fixture("serper_shopping_handmade.json") if self.body is None else self.body
        return Response(self.status, url, json.dumps(body).encode())


class FakeSerpApi:
    def __init__(self, status=200, body=None, error=None):
        self.urls = []
        self.status = status
        self.body = body
        self.error = error

    def __call__(self, url, headers):
        self.urls.append(url)
        if self.error is not None:
            raise self.error
        body = fixture("serpapi_google_shopping.json") if self.body is None else self.body
        return Response(self.status, url, json.dumps(body).encode())


def clock():
    return datetime(2026, 12, 8, 18, tzinfo=UTC)


def serper_client(tmp_path, post=None):
    post = post or FakeSerper()
    return SerperSearch(SERPER_KEY, post=post, cache_dir=tmp_path, clock=clock), post


def serpapi_client(tmp_path, fetch=None):
    fetch = fetch or FakeSerpApi()
    return SerpApiSearch(SERPAPI_KEY, fetch=fetch, cache_dir=tmp_path, clock=clock), fetch


def test_listings_parse_prices_links_and_drop_duplicates_and_priceless_ones():
    hits = parse_shopping(fixture("serper_shopping_handmade.json"))
    # "Price varies" has no amount and "€19,95" isn't dollars: both left out. The second
    # "Woolly" item is the same product at the same store.
    assert [h.listing.title for h in hits] == [
        "Trail Merino Crew Sock 3-Pack",
        "Woolly Merino Crew Socks",
        "Expedition Merino Sock Bundle",
    ]
    trail, woolly, bundle = hits
    assert trail.listing.url.startswith("https://trailsocks.example/products/merino-crew-3pk")
    assert trail.listing.price_cents == 3900 and trail.listing.review_count == 812
    assert trail.listing.rating == 4.6 and trail.listing.snippet == "Free shipping"
    # Google's own product page isn't a store link; it's kept as the product link.
    assert woolly.listing.url == "" and "ibp=oshop" in woolly.product_link
    assert woolly.listing.price_cents == 2000 and woolly.product_id == "1111"
    assert woolly.listing.snippet == "$4.99 shipping; 10+ offers"
    assert bundle.listing.url == "https://bigoutdoor.example/p/merino-bundle"
    assert bundle.listing.price_cents == 129900 and bundle.position == 3


def test_offer_ids_are_made_the_same_way_as_serpapis():
    from steward.shopping.live.models import make_offer_id

    woolly = parse_shopping(fixture("serper_shopping_handmade.json"))[1]
    assert woolly.listing.offer_id == make_offer_id("Woolly Goods", "1111")
    no_id = parse_shopping({"shopping": [{"title": "X", "source": "S", "price": "$5", "link": ""}]})
    assert no_id[0].listing.offer_id == make_offer_id("S", "X")


@pytest.mark.parametrize(
    "price, cents",
    [
        ("$24.99", 2499),
        ("$1,299.00", 129900),
        ("From $20", 2000),
        ("$10.00 - $15.00", 1000),
        ("Price varies", None),
        ("€19,95", None),
        ("C$30.00", None),
        (None, None),
        ("", None),
    ],
)
def test_prices(price, cents):
    item = {"title": "Sock", "source": "S", "link": "https://s.example/p", "price": price}
    hits = parse_shopping({"shopping": [item]})
    assert [h.listing.price_cents for h in hits] == ([] if cents is None else [cents])


def test_sponsored_items_and_ads_are_marked():
    hits = parse_shopping(fixture("serper_shopping_handmade.json"))
    assert [h.listing.sponsored for h in hits] == [True, False, False]
    ad = {"title": "Ad sock", "source": "A", "link": "https://a.example/p", "price": "$9"}
    both = parse_shopping({"ads": [ad], "shopping": [{**ad, "title": "Plain", "source": "B"}]})
    assert [h.listing.sponsored for h in both] == [True, False]


def test_malformed_responses_are_no_listings():
    assert parse_shopping({}) == []
    assert parse_shopping({"shopping": "oops"}) == []
    assert parse_shopping({"shopping": [None, 3, {"price": "$5"}]}) == []


def test_a_search_posts_the_key_in_a_header_and_is_cached_without_it(tmp_path):
    c, post = serper_client(tmp_path)
    first = c.search("Merino  Wool crew socks")
    again = c.search("merino wool crew socks", page=1)
    assert [h.listing.offer_id for h in first] == [h.listing.offer_id for h in again]
    assert len(post.calls) == 1 and c.billed == 1
    url, headers, body = post.calls[0]
    assert url == "https://google.serper.dev/shopping" and headers["X-API-KEY"] == SERPER_KEY
    assert body == {"q": "Merino Wool crew socks", "gl": "us", "hl": "en", "num": 20, "page": 1}
    assert SERPER_KEY not in url
    saved = list(tmp_path.rglob("*.json"))
    assert len(saved) == 1 and saved[0].parent.parent.name == "serper"
    assert SERPER_KEY not in saved[0].read_text()
    assert SERPER_KEY not in (tmp_path / "serper" / "usage.jsonl").read_text()
    c.search("merino wool crew socks", page=2)
    assert len(post.calls) == 2 and post.calls[1][2]["page"] == 2


def test_the_record_hook_sees_every_answer_without_the_key(tmp_path):
    c, _ = serper_client(tmp_path, FakeSerper(body={"shopping": [], "echo": SERPER_KEY}))
    seen = []
    c.record = lambda request, response: seen.append((request, response))
    c.search("socks")
    c.search("socks")
    assert len(seen) == 2 and SERPER_KEY not in json.dumps(seen)


def test_the_cache_key_differs_by_provider(tmp_path):
    a, _ = serpapi_client(tmp_path)
    b, _ = serper_client(tmp_path)
    a.search("merino wool crew socks")
    assert not a.would_bill(a.search_request("merino wool crew socks"))
    assert b.would_bill(b.search_request("merino wool crew socks"))
    b.search("merino wool crew socks")
    dirs = sorted(p.relative_to(tmp_path).parts[0] for p in tmp_path.rglob("*-*.json"))
    assert dirs == ["serpapi", "serper"]


@pytest.mark.parametrize(
    "status, body, code",
    [
        (401, {"message": "Unauthorized."}, "bad_key"),
        (403, {"message": "Unauthorized.", "statusCode": 403}, "bad_key"),
        (429, {"message": "Too many requests"}, "rate_limited"),
        (400, {"message": "Not enough credits", "statusCode": 400}, "search_quota"),
        (400, {"message": f"Bad query for key {SERPER_KEY}"}, "search_failed"),
        (500, {}, "search_failed"),
    ],
)
def test_errors_say_what_happened_and_never_the_key(tmp_path, status, body, code):
    c, _ = serper_client(tmp_path, FakeSerper(status, body))
    with pytest.raises(ServiceError) as e:
        c.search("socks")
    assert e.value.code == code and c.billed == 0
    assert SERPER_KEY not in str(e.value) and SERPER_KEY not in e.value.message


def test_no_key_no_client(monkeypatch):
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    assert SerperSearch.from_env() is None
    with pytest.raises(ValueError):
        SerperSearch("")
    with pytest.raises(SystemExit):
        serper.main(["socks"])


# --- Store links by web search ---------------------------------------------------------------------


def test_a_listing_without_a_store_link_gets_a_web_token():
    trail, woolly, bundle = parse_shopping(fixture("serper_shopping_handmade.json"))
    assert trail.offers_token == "" and bundle.offers_token == ""
    assert read_web_token(woolly.offers_token) == ("Woolly Merino Crew Socks", "Woolly Goods")


def test_offers_find_the_stores_own_page_with_one_web_search(tmp_path):
    c, post = serper_client(tmp_path)
    woolly = c.search("merino wool crew socks")[1]
    assert c.handles(woolly.offers_token) and not c.handles("tok-1111")
    assert c.would_bill(c.offers_request(woolly.offers_token))
    [offer] = c.offers(woolly.offers_token)
    # The review site and Google's own page come first in the fixture; the store's domain wins.
    assert offer.store == "Woolly Goods"
    assert offer.url == "https://woollygoods.example/products/merino-crew"
    url, headers, body = post.calls[1]
    assert url == "https://google.serper.dev/search" and headers["X-API-KEY"] == SERPER_KEY
    assert body == {"q": "Woolly Merino Crew Socks Woolly Goods", "gl": "us", "hl": "en"}
    assert c.billed == 2  # the search and the lookup
    assert not c.would_bill(c.offers_request(woolly.offers_token))
    assert c.offers(woolly.offers_token) == [offer] and len(post.calls) == 2  # cached
    usage = (tmp_path / "serper" / "usage.jsonl").read_text().splitlines()
    assert [json.loads(line)["engine"] for line in usage] == ["shopping", "search"]
    assert json.loads(usage[0])["credits"] == 2  # what the fixture says Serper charged


def test_no_result_on_the_stores_domain_is_no_offer(tmp_path):
    web = {"organic": [{"link": "https://reviews.example/woolly"}, {"title": "no link"}, 7]}
    c, _ = serper_client(tmp_path, FakeSerper(web=web))
    assert c.offers(web_token("Woolly Merino Crew Socks", "Woolly Goods")) == []
    assert c.billed == 1  # still a billed lookup
    assert c.offers("tok-1111") == [] and c.billed == 1  # not a web token: nothing asked
