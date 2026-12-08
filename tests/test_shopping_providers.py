"""Choosing a provider, the chain between them, SerpApi's monthly cap and the store-name match.
Fakes only: no key, no network."""

import json
from datetime import UTC, datetime

import pytest
from test_shopping_search import FakeSerpApi as SerpApiByEngine
from test_shopping_searchapi import KEY as SEARCHAPI_KEY
from test_shopping_searchapi import FakeSearchApi
from test_shopping_serper import SERPAPI_KEY, SERPER_KEY, FakeSerpApi, FakeSerper

from steward.sandbox.world import ServiceError
from steward.shopping.live import providers
from steward.shopping.live.providers import ChainSearch, search_from_env
from steward.shopping.live.search import SerpApiSearch, domain_matches_store, web_token
from steward.shopping.live.searchapi import SearchApiSearch
from steward.shopping.live.serper import SerperSearch


def clock():
    return datetime(2026, 12, 8, 18, tzinfo=UTC)


def serpapi(tmp_path, fetch=None, **kw):
    return SerpApiSearch(
        SERPAPI_KEY, fetch=fetch or FakeSerpApi(), cache_dir=tmp_path, clock=clock, **kw
    )


def serper(tmp_path, post=None):
    return SerperSearch(SERPER_KEY, post=post or FakeSerper(), cache_dir=tmp_path, clock=clock)


def searchapi(tmp_path, fetch=None):
    return SearchApiSearch(
        SEARCHAPI_KEY, fetch=fetch or FakeSearchApi(), cache_dir=tmp_path, clock=clock
    )


@pytest.fixture(autouse=True)
def fresh_env(monkeypatch):
    for name in (
        "STEWARD_SEARCH_PROVIDER",
        "STEWARD_SEARCH_ORDER",
        "STEWARD_SERPAPI_MONTHLY_CAP",
        "SERPAPI_API_KEY",
        "SERPER_API_KEY",
        "SEARCHAPI_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(providers, "_DEAD", set())


# --- search_from_env ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "provider, keys, expected",
    [
        ("", "abc", SerpApiSearch),
        ("", "bc", SerperSearch),
        ("", "c", SearchApiSearch),
        ("", "", None),
        ("serpapi", "abc", SerpApiSearch),
        ("serpapi", "bc", None),
        ("serper", "abc", SerperSearch),
        ("serper", "ac", None),
        ("searchapi", "abc", SearchApiSearch),
        ("searchapi", "ab", None),
        ("auto", "abc", ChainSearch),
        ("auto", "ac", ChainSearch),
        ("auto", "a", SerpApiSearch),
        ("AUTO", "c", SearchApiSearch),
        ("auto", "", None),
    ],
)
def test_the_provider_comes_from_env(monkeypatch, tmp_path, provider, keys, expected):
    monkeypatch.setenv("STEWARD_SEARCH_PROVIDER", provider)
    for letter, env in zip("abc", ("SERPAPI_API_KEY", "SERPER_API_KEY", "SEARCHAPI_API_KEY")):
        monkeypatch.setenv(env, "k-" + letter if letter in keys else "")
    client = search_from_env(cache_dir=tmp_path)
    assert (client is None) if expected is None else type(client) is expected


def test_auto_uses_the_default_order_or_the_one_in_env(monkeypatch, tmp_path):
    monkeypatch.setenv("STEWARD_SEARCH_PROVIDER", "auto")
    for env in ("SERPAPI_API_KEY", "SERPER_API_KEY", "SEARCHAPI_API_KEY"):
        monkeypatch.setenv(env, "k")
    chain = search_from_env(cache_dir=tmp_path)
    assert [p.provider for p in chain.providers] == ["serpapi", "serper", "searchapi"]
    assert chain.provider == "serpapi"
    monkeypatch.setenv("STEWARD_SEARCH_ORDER", " Serper, searchapi ,serper")
    chain = search_from_env(cache_dir=tmp_path)
    assert [p.provider for p in chain.providers] == ["serper", "searchapi"]
    # Unset, the order also picks the single provider.
    monkeypatch.setenv("STEWARD_SEARCH_PROVIDER", "")
    assert type(search_from_env(cache_dir=tmp_path)) is SerperSearch


def test_an_argument_overrides_env(monkeypatch, tmp_path):
    monkeypatch.setenv("STEWARD_SEARCH_PROVIDER", "serpapi")
    monkeypatch.setenv("SERPAPI_API_KEY", "k1")
    monkeypatch.setenv("SERPER_API_KEY", "k2")
    assert type(search_from_env(tmp_path, provider="serper")) is SerperSearch


@pytest.mark.parametrize(
    "env, value, match",
    [
        ("STEWARD_SEARCH_PROVIDER", "bing", "serpapi, serper, searchapi, auto"),
        ("STEWARD_SEARCH_ORDER", "serpapi,bing", "names from"),
        ("STEWARD_SERPAPI_MONTHLY_CAP", "lots", "whole number"),
        ("STEWARD_SERPAPI_MONTHLY_CAP", "-1", "0 or more"),
    ],
)
def test_bad_settings_are_errors(monkeypatch, env, value, match):
    monkeypatch.setenv("STEWARD_SEARCH_PROVIDER", "auto")
    monkeypatch.setenv("SERPAPI_API_KEY", "k1")
    monkeypatch.setenv(env, value)
    with pytest.raises(ValueError, match=match):
        search_from_env()


def test_only_serpapi_configured_is_the_same_client_as_before(monkeypatch, tmp_path):
    monkeypatch.setenv("SERPAPI_API_KEY", "k1")
    client = search_from_env(cache_dir=tmp_path)
    assert type(client) is SerpApiSearch and client.api_key == "k1" and client.cache_dir == tmp_path
    assert client.monthly_cap is None


def test_offline_clients_need_no_key_and_cannot_call(tmp_path):
    chain = search_from_env(tmp_path, provider="auto", offline=True)
    assert [p.provider for p in chain.providers] == ["serpapi", "serper", "searchapi"]
    for p in chain.providers:
        assert p.would_bill(p.search_request("socks"))
        with pytest.raises(RuntimeError, match="no search calls"):
            p.search("socks")
        assert p.api_key == "dry-run"


def test_the_missing_key_message_names_what_to_set():
    assert "SERPER_API_KEY" in providers.missing_key("serper")
    assert "SEARCHAPI_API_KEY" in providers.missing_key("searchapi")
    both = providers.missing_key("auto")
    assert all(k in both for k in ("SERPAPI_API_KEY", "SERPER_API_KEY", "SEARCHAPI_API_KEY"))


# --- The chain ------------------------------------------------------------------------------------


def chain(tmp_path, *clients):
    said = []
    return ChainSearch(list(clients), dead=set(), say=said.append), said


@pytest.mark.parametrize(
    "fetch, code",
    [
        (FakeSerpApi(429, {"error": "Your account has run out of searches."}), "rate_limited"),
        (FakeSerpApi(200, {"error": "Your account has run out of searches."}), "search_failed"),
        (FakeSerpApi(401, {"error": "Invalid API key."}), "bad_key"),
        (
            FakeSerpApi(error=ServiceError("unreachable", "Couldn't reach serpapi.com")),
            "unreachable",
        ),
    ],
    ids=["429", "out-of-searches", "bad-key", "network"],
)
def test_the_chain_moves_on_and_stays_there(tmp_path, fetch, code):
    c, said = chain(tmp_path, serpapi(tmp_path, fetch), serper(tmp_path))
    assert c.provider == "serpapi"
    hits = c.search("merino wool crew socks")
    assert "srsltid=fixture" in hits[0].listing.url  # only in the Serper fixture
    assert c.provider == "serper" and c.answering == "serper" and len(fetch.urls) == 1
    c.search("wool beanie")
    assert len(fetch.urls) == 1 and len(c.providers[1].post.calls) == 2  # SerpApi not retried
    assert c.offers("tok-1111") == []  # SerpApi's token, and SerpApi is gone
    assert said == [f"search: SerpApi failed ({code}); using Serper from now on"]
    assert SERPAPI_KEY not in said[0] and SERPER_KEY not in said[0]


def test_the_chain_keeps_the_first_provider_while_it_works(tmp_path):
    c, said = chain(tmp_path, serpapi(tmp_path), serper(tmp_path))
    assert c.search("merino wool crew socks")[0].listing.title == "Trail Merino Crew Sock 3-Pack"
    assert c.provider == "serpapi" and not c.providers[1].post.calls and c.billed == 1
    assert said == []
    broken, _ = chain(
        tmp_path / "b", serpapi(tmp_path / "b", FakeSerpApi(500, {})), serper(tmp_path)
    )
    with pytest.raises(ServiceError) as e:
        broken.search("socks")
    assert e.value.code == "search_failed" and not broken.providers[1].post.calls


def test_the_chain_runs_through_all_three_and_then_stops(tmp_path):
    c, said = chain(
        tmp_path,
        serpapi(tmp_path, FakeSerpApi(401, {"error": "Invalid API key."})),
        serper(tmp_path, FakeSerper(400, {"message": "Not enough credits"})),
        searchapi(tmp_path),
    )
    hits = c.search("merino wool crew socks")
    assert hits[0].listing.title == "Sponsored Merino Sock" and c.provider == "searchapi"
    assert said == [
        "search: SerpApi failed (bad_key); using Serper from now on",
        "search: Serper failed (search_quota); using SearchAPI.io from now on",
    ]
    c.providers[2].fetch.status = 429
    c.providers[2].fetch.body = {"error": "Monthly search limit reached"}
    with pytest.raises(ServiceError) as e:
        c.search("wool beanie")
    assert e.value.code == "no_search_provider" and said[-1].endswith("none left from now on")
    with pytest.raises(ServiceError):
        c.search("anything")


def test_web_tokens_go_to_a_provider_that_handles_them(tmp_path):
    c, _ = chain(
        tmp_path, serpapi(tmp_path, SerpApiByEngine()), serper(tmp_path), searchapi(tmp_path)
    )
    token = web_token("Woolly Merino Crew Socks", "Woolly Goods")
    assert c.handles(token) and c.handles("tok-1111")
    request = c.offers_request(token)
    assert request["engine"] == "search"  # Serper's, the first that handles web tokens
    assert c.would_bill(request)
    [offer] = c.offers(token)
    assert offer.url == "https://woollygoods.example/products/merino-crew"
    assert not c.would_bill(request) and c.billed == 1
    # SerpApi's own token goes to SerpApi.
    assert c.offers_request("tok-1111")["engine"] == "google_immersive_product"
    assert c.offers("tok-1111") and c.billed == 2


def test_a_web_lookup_falls_through_to_the_next_provider(tmp_path):
    c, _ = chain(
        tmp_path,
        serper(tmp_path, FakeSerper(403, {"message": "Unauthorized."})),
        searchapi(tmp_path),
    )
    [offer] = c.offers(web_token("Woolly Merino Crew Socks", "Woolly Goods"))
    assert offer.url == "https://www.woollygoods.example/products/merino-crew"
    assert c.provider == "searchapi"


def test_the_record_hook_reaches_every_provider(tmp_path):
    c, _ = chain(tmp_path, serpapi(tmp_path), serper(tmp_path), searchapi(tmp_path))

    def hook(request, response):
        pass

    c.record = hook
    assert all(p.record is hook for p in c.providers) and c.record is hook


def test_the_chain_state_is_shared_across_clients_made_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("STEWARD_SEARCH_PROVIDER", "auto")
    monkeypatch.setenv("SERPAPI_API_KEY", "k1")
    monkeypatch.setenv("SERPER_API_KEY", "k2")
    first, second = search_from_env(cache_dir=tmp_path), search_from_env(cache_dir=tmp_path)
    first._drop(first.providers[0], ServiceError("rate_limited", "out"))
    assert second.provider == "serper"


# --- SerpApi's monthly cap ------------------------------------------------------------------------


def usage_lines(tmp_path, *ats):
    path = tmp_path / "serpapi" / "usage.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        for at in ats:
            f.write(json.dumps({"at": at, "engine": "google_shopping", "q": "x"}) + "\n")


def test_the_cap_counts_this_months_billed_searches_and_refuses_before_the_call(tmp_path):
    usage_lines(tmp_path, "2026-11-30T23:00:00+00:00", "2026-12-01T01:00:00+00:00")
    fetch = FakeSerpApi()
    c = serpapi(tmp_path, fetch, monthly_cap=2)
    assert c.month_billed() == 1  # November's line doesn't count
    c.search("merino wool crew socks")  # the 2nd this month: allowed
    assert c.month_billed() == 2 and len(fetch.urls) == 1
    c.search("merino wool crew socks")  # cached: free, so not refused
    with pytest.raises(ServiceError) as e:
        c.search("wool beanie")
    assert e.value.code == "search_quota" and "STEWARD_SERPAPI_MONTHLY_CAP=2" in e.value.message
    assert len(fetch.urls) == 1 and c.billed == 1


def test_a_cap_of_zero_refuses_every_billed_search_and_the_chain_moves_on(tmp_path):
    fetch = FakeSerpApi()
    c, said = chain(tmp_path, serpapi(tmp_path, fetch, monthly_cap=0), serper(tmp_path))
    assert c.search("merino wool crew socks") and c.provider == "serper"
    assert fetch.urls == [] and said == [
        "search: SerpApi failed (search_quota); using Serper from now on"
    ]


def test_the_cap_comes_from_env_and_unset_means_none(monkeypatch, tmp_path):
    monkeypatch.setenv("SERPAPI_API_KEY", "k1")
    assert search_from_env(tmp_path).monthly_cap is None
    monkeypatch.setenv("STEWARD_SERPAPI_MONTHLY_CAP", " 150 ")
    assert search_from_env(tmp_path).monthly_cap == 150
    assert search_from_env(tmp_path, offline=True).monthly_cap == 150


def test_without_a_cache_the_cap_counts_this_process(tmp_path):
    fetch = FakeSerpApi()
    c = SerpApiSearch(SERPAPI_KEY, fetch=fetch, cache_dir=None, clock=clock, monthly_cap=1)
    c.search("socks")
    with pytest.raises(ServiceError, match="monthly cap"):
        c.search("socks")


# --- Store names and domains ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "url, store, same",
    [
        ("https://www.bestbuy.com/site/x", "Best Buy", True),
        ("https://www.walmart.com/ip/1", "Walmart - Aojiolo", True),
        ("https://www.dickssportinggoods.com/p/x", "Dick's Sporting Goods", True),
        ("https://www.homedepot.com/p/x", "The Home Depot", True),
        ("https://www.amazon.co.uk/dp/x", "Amazon.com", True),
        ("https://us.princesspolly.com/products/x", "Princess Polly", True),
        ("https://www.peppermayo.com/products/x", "peppermayo.com", True),
        ("https://www.rei.com/product/1", "REI", True),
        ("https://www.nike.com/t/x", "Nike", True),
        ("https://www.costco.com/x.html", "Costco", True),
        ("https://www.freightliner.com/x", "REI", False),
        ("https://stockx.com/nike-air-force-1", "Nike", False),
        ("https://reviews.example/socks", "Woolly Goods", False),
        ("https://www.target.com/p/x", "", False),
    ],
)
def test_a_domain_loosely_matches_a_store_name(url, store, same):
    assert domain_matches_store(url, store) is same


def test_the_live_store_track_uses_the_same_choice(monkeypatch):
    from steward.shopping.live_store import make_search

    monkeypatch.setenv("SERPAPI_API_KEY", "k1")
    monkeypatch.setenv("SEARCHAPI_API_KEY", "k3")
    assert type(make_search()) is SerpApiSearch
    assert type(make_search("searchapi")) is SearchApiSearch
    with pytest.raises(ServiceError, match="search_unavailable"):
        make_search("serper")
