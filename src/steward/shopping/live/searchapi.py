"""Keyword search over Google Shopping, through SearchAPI.io: a third provider.

Two calls to `GET https://www.searchapi.io/api/v1/search`, with the key in an
`Authorization: Bearer` header (never in the URL):
- `engine=google_shopping&q=...`: listings. Its `shopping_results` items have roughly `title`,
  `seller`, `price` ("$24.99"), `extracted_price`, `product_link`, `product_id`, `offers_link`,
  `rating`, `reviews`, `delivery`, `thumbnail` and `position`.
- `engine=google&q=...`: a web search. A listing whose links are Google's own pages gets a `web:`
  offers token, and `offers(token)` searches the web for "<title> <store>" and takes the first
  `organic_results` link on the store's own domain. One billed call per lookup.

That schema is read from SearchAPI.io's documentation and not yet checked against a real response:
`tests/fixtures/shopping/searchapi_*_handmade.json` are written by hand. The first run with a real
key is the check: `python -m steward.shopping.live.searchapi "merino socks" --offers` prints what it
parsed and saves the raw responses in the cache (`runs/shopping-cache/searchapi/<day>/`), which can
replace the fixtures.

Responses are cached the same way as SerpApi's, with `usage.jsonl` counting billed calls. The key
never goes into a URL, the cache, a record or an error message, and redirects aren't followed, so
the header can't be sent anywhere else.
"""

from __future__ import annotations

import argparse
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

from steward.sandbox.world import ServiceError
from steward.shopping.live.http import MAX_BYTES, USER_AGENT, Fetch, Response, check_url
from steward.shopping.live.models import https_image_url, make_offer_id, price_cents
from steward.shopping.live.search import (
    DEFAULT_CACHE,
    NO_RESULTS,
    CachedSearch,
    Record,
    SearchHit,
    StoreOffer,
    _number,
    _scrub,
    _whole,
    read_web_token,
    store_link,
    web_offers,
    web_query,
    web_token,
)
from steward.shopping.live.serper import _NoRedirects
from steward.shopping.models import Listing

SEARCHAPI_URL = "https://www.searchapi.io/api/v1/search"
KEY_ENV = "SEARCHAPI_API_KEY"
MISSING_KEY = (
    f"No SearchAPI.io key. Put {KEY_ENV}=... in .env (searchapi.io, Dashboard, API key) "
    "and run with `uv run --env-file .env ...`."
)
_QUOTA_WORDS = ("credit", "quota", "limit", "plan", "subscription")

_OPENER = urllib.request.build_opener(_NoRedirects)


def api_get(url: str, headers: dict[str, str], timeout: float = 20.0) -> Response:
    """A GET that doesn't follow redirects (the key is in a header). HTTP errors come back as
    responses; only an unreachable host raises."""
    check_url(url)
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, **headers}, method="GET"
    )
    try:
        with _OPENER.open(request, timeout=timeout) as r:
            return Response(r.status, r.geturl(), r.read(MAX_BYTES), dict(r.headers.items()))
    except urllib.error.HTTPError as e:
        data = e.read(MAX_BYTES) if e.fp is not None else b""
        return Response(e.code, url, data, dict(e.headers.items()) if e.headers else {})
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        host = urlparse(url).hostname or url
        raise ServiceError(
            "unreachable", f"Couldn't reach {host}: {getattr(e, 'reason', e)}"
        ) from e


class SearchApiSearch(CachedSearch):
    """A `SearchProvider`: `search`, `offers` (a web search for the store's page),
    `search_request`, `offers_request`, `would_bill`, `handles`, `billed` and `record`."""

    provider = "searchapi"

    def __init__(
        self,
        api_key: str,
        fetch: Fetch = api_get,
        cache_dir: Path | None = DEFAULT_CACHE,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        country: str = "us",
        language: str = "en",
        location: str | None = None,
    ) -> None:
        if not api_key:
            raise ValueError(MISSING_KEY)
        self.api_key = api_key
        self.fetch = fetch
        self.cache_dir = cache_dir
        self.clock = clock
        self.country = country
        self.language = language
        self.location = location
        self.billed = 0  # calls SearchAPI.io charged for in this process
        # Called with (request, response) for every answer, cached or not. No key in either.
        self.record: Record | None = None

    @classmethod
    def from_env(cls, **kwargs: Any) -> SearchApiSearch | None:
        """A client when the key is set, else None."""
        key = os.environ.get(KEY_ENV, "").strip()
        return cls(key, **kwargs) if key else None

    def search(self, query: str) -> list[SearchHit]:
        """Every listing Google returns for `query`: one billed search per query per day."""
        return parse_shopping(self._get(self.search_request(query)))

    def offers(self, token: str) -> list[StoreOffer]:
        """The store's own page for a listing with a `web:` token, found by one web search."""
        wanted = read_web_token(token)
        if wanted is None:
            return []
        raw = self._get(self.offers_request(token))
        organic = raw.get("organic_results")
        items = organic if isinstance(organic, list) else []
        return web_offers(
            wanted[1], [str(r.get("link") or "") for r in items if isinstance(r, dict)]
        )

    def search_request(self, query: str) -> dict[str, str]:
        return self._params("google_shopping", " ".join(query.split()))

    def offers_request(self, token: str) -> dict[str, str]:
        title, store = read_web_token(token) or ("", "")
        return self._params("google", web_query(title, store))

    def handles(self, token: str) -> bool:
        return read_web_token(token) is not None

    def _params(self, engine: str, q: str) -> dict[str, str]:
        params = {"engine": engine, "q": q, "gl": self.country, "hl": self.language}
        if self.location:
            params["location"] = self.location
        return params

    def _get(self, params: dict[str, str]) -> dict[str, Any]:
        cached = self._cached(params)
        if cached is not None:
            return self._answer(params, cached)
        response = self.fetch(
            f"{SEARCHAPI_URL}?{urlencode(params)}",
            {"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"},
        )
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        error = str(body.get("error") or body.get("message") or "")
        error = error.replace(self.api_key, "[key]")[:200]
        if response.status in (401, 403):
            raise ServiceError(
                "bad_key", "SearchAPI.io refused the API key. Check SEARCHAPI_API_KEY."
            )
        if not response.ok and any(w in error.casefold() for w in _QUOTA_WORDS):
            raise ServiceError("search_quota", f"SearchAPI.io says the account is out: {error}")
        if response.status == 429:
            raise ServiceError(
                "rate_limited", "SearchAPI.io says too many searches; try again later."
            )
        if error and NO_RESULTS in error:
            body = {**body, "shopping_results": [], "organic_results": []}
        elif error or not response.ok:
            raise ServiceError(
                "search_failed", f"SearchAPI.io: {error or f'HTTP {response.status}'}"
            )
        body = _scrub(body, self.api_key)
        self._save(params, body)
        return self._answer(params, body)


def parse_shopping(raw: dict[str, Any]) -> list[SearchHit]:
    """Listings from a SearchAPI.io `google_shopping` response, ads marked sponsored, duplicates
    dropped. Listings without a dollar price are left out."""
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for key, sponsored in (
        ("ads", True),
        ("shopping_ads", True),
        ("shopping_results", False),
        ("inline_shopping_results", False),
    ):
        items = raw.get(key)
        for i, r in enumerate(items if isinstance(items, list) else []):
            if not isinstance(r, dict) or not r.get("title"):
                continue
            price = (
                price_cents(r.get("extracted_price"))
                if r.get("extracted_price") is not None
                else price_cents(r.get("price"))
            )
            if price is None:
                continue
            product_link = str(r.get("product_link") or "")
            link = store_link(str(r.get("link") or "")) or store_link(product_link)
            store = str(r.get("seller") or r.get("source") or urlparse(link).hostname or "")
            product_id = str(r.get("product_id") or "")
            said = [str(r.get("delivery") or ""), str(r.get("snippet") or "")]
            said += [str(x) for x in r.get("extensions") or [] if isinstance(x, str)]
            listing = Listing(
                offer_id=make_offer_id(store, product_id or link or str(r["title"])),
                title=str(r["title"]),
                store=store,
                price_cents=price,
                url=link,
                rating=_number(r.get("rating")),
                review_count=_whole(r.get("reviews")),
                sponsored=sponsored or r.get("sponsored") is True,
                snippet="; ".join(s for s in said if s)[:300],
                image_url=https_image_url(r.get("thumbnail") or r.get("image")),
            )
            if listing.offer_id in seen:
                continue
            seen.add(listing.offer_id)
            hits.append(
                SearchHit(
                    listing=listing,
                    product_id=product_id,
                    product_link="" if link else product_link or str(r.get("offers_link") or ""),
                    offers_token="" if link else web_token(listing.title, store),
                    position=_whole(r.get("position")) or i + 1,
                )
            )
    return hits


def main(argv: Sequence[str] | None = None) -> int:
    """Check with a real key: prints the parsed listings and saves the raw responses."""
    parser = argparse.ArgumentParser(description="Search Google Shopping through SearchAPI.io")
    parser.add_argument("query")
    parser.add_argument(
        "--offers",
        action="store_true",
        help="Also find the store's page for the first listing without one (one more credit)",
    )
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    args = parser.parse_args(argv)
    client = SearchApiSearch.from_env(cache_dir=args.cache)
    if client is None:
        parser.error(MISSING_KEY)
    hits = client.search(args.query)
    for h in hits[:20]:
        price = f"${h.listing.price_cents / 100:,.2f}"
        flags = (" [ad]" if h.listing.sponsored else "") + ("" if h.listing.url else " [no link]")
        print(
            f"{h.position:>3}. {price:>10}  {h.listing.store[:24]:<24} {h.listing.title[:60]}{flags}"
        )
    print(f"{len(hits)} listings")
    if args.offers and hits:
        first = next((h for h in hits if h.offers_token), None)
        if first is None:
            print("Every listing has a store link.")
        else:
            print(f"\nStore page for: {first.listing.title[:70]} ({first.listing.store})")
            found = client.offers(first.offers_token)
            print(f"  {found[0].url}" if found else "  none found on the store's own domain")
    print(f"\nBilled calls this run: {client.billed}. Raw responses: {args.cache}/searchapi/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
