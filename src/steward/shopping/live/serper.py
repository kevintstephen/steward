"""Keyword search over Google Shopping, through Serper (serper.dev): a second provider for when
SerpApi isn't set up or has run out of searches.

Two endpoints, with the key in an `X-API-KEY` header:
- `POST https://google.serper.dev/shopping`: listings. Its `shopping` items have `title`, `source`
  (the store), `link`, `price` ("$24.99"), `delivery`, `offers`, `imageUrl`, `rating`,
  `ratingCount`, `productId` and `position`.
- `POST https://google.serper.dev/search`: a web search. Serper has no call for a product's offers
  at several stores, so a listing whose link is Google's own page gets a `web:` offers token, and
  `offers(token)` searches the web for "<title> <store>" and takes the first `organic` result on
  the store's own domain. One billed call per lookup, cached for the day like a search.

Field names follow Serper's homepage examples and an unofficial reference; Serper publishes no
schema. `tests/fixtures/shopping/serper_*_handmade.json` are written by hand from them, so the
first run with a real key is a check: `python -m steward.shopping.live.serper "merino socks"
--offers` prints what it parsed and saves the raw responses in the cache.

Responses are cached on disk the same way as SerpApi's (`runs/shopping-cache/serper/<day>/`),
with `usage.jsonl` counting billed calls (and the `credits` Serper says it charged, when it says).
The key is sent only in the header: it never goes into a URL, the cache, a record or an error.
`providers.search_from_env` picks the provider, or a chain of them, from `.env`.
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from steward.sandbox.world import ServiceError
from steward.shopping.live.http import MAX_BYTES, USER_AGENT, Response, check_url
from steward.shopping.live.models import https_image_url, make_offer_id, price_cents
from steward.shopping.live.search import (
    DEFAULT_CACHE,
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
from steward.shopping.models import Listing

SERPER_URL = "https://google.serper.dev/shopping"
SERPER_SEARCH_URL = "https://google.serper.dev/search"
KEY_ENV = "SERPER_API_KEY"
MISSING_KEY = (
    f"No Serper key. Put {KEY_ENV}=... in .env (serper.dev, API Key) "
    "and run with `uv run --env-file .env ...`."
)

Post = Callable[[str, dict[str, str], bytes], Response]


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None  # an API answers, it doesn't redirect: the 3xx comes back as a response


_OPENER = urllib.request.build_opener(_NoRedirects)


def http_post(url: str, headers: dict[str, str], body: bytes, timeout: float = 20.0) -> Response:
    """A JSON POST. HTTP errors come back as responses; only an unreachable host raises."""
    check_url(url)
    request = urllib.request.Request(
        url,
        data=body,
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json", **headers},
        method="POST",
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


class SerperSearch(CachedSearch):
    """A `SearchProvider`: `search`, `offers` (a web search for the store's page),
    `search_request`, `offers_request`, `would_bill`, `handles`, `billed` and `record`."""

    provider = "serper"

    def __init__(
        self,
        api_key: str,
        post: Post = http_post,
        cache_dir: Path | None = DEFAULT_CACHE,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        country: str = "us",
        language: str = "en",
        location: str | None = None,
        num: int = 20,
    ) -> None:
        if not api_key:
            raise ValueError(MISSING_KEY)
        self.api_key = api_key
        self.post = post
        self.cache_dir = cache_dir
        self.clock = clock
        self.country = country
        self.language = language
        self.location = location
        self.num = num
        self.billed = 0  # calls Serper charged for in this process
        # Called with (request, response) for every answer, cached or not. No key in either.
        self.record: Record | None = None

    @classmethod
    def from_env(cls, **kwargs: Any) -> SerperSearch | None:
        """A client when the key is set, else None."""
        key = os.environ.get(KEY_ENV, "").strip()
        return cls(key, **kwargs) if key else None

    def search(self, query: str, page: int = 1) -> list[SearchHit]:
        """Every listing Google returns for `query` on `page`: one billed search per day."""
        return parse_shopping(self._get(self.search_request(query, page)))

    def offers(self, token: str) -> list[StoreOffer]:
        """The store's own page for a listing with a `web:` token, found by one web search."""
        wanted = read_web_token(token)
        if wanted is None:
            return []
        raw = self._get(self.offers_request(token))
        organic = raw.get("organic")
        links = (
            [str(r.get("link") or "") for r in organic if isinstance(r, dict)]
            if isinstance(organic, list)
            else []
        )
        return web_offers(wanted[1], links)

    def search_request(self, query: str, page: int = 1) -> dict[str, str]:
        params = {"engine": "shopping", "q": " ".join(query.split())}
        params |= {"gl": self.country, "hl": self.language, "num": str(self.num), "page": str(page)}
        if self.location:
            params["location"] = self.location
        return params

    def offers_request(self, token: str) -> dict[str, str]:
        title, store = read_web_token(token) or ("", "")
        params = {"engine": "search", "q": web_query(title, store)}
        params |= {"gl": self.country, "hl": self.language}
        if self.location:
            params["location"] = self.location
        return params

    def handles(self, token: str) -> bool:
        return read_web_token(token) is not None

    def _get(self, params: dict[str, str]) -> dict[str, Any]:
        cached = self._cached(params)
        if cached is not None:
            return self._answer(params, cached)
        body: dict[str, Any] = {k: v for k, v in params.items() if k != "engine"}
        for whole in ("num", "page"):
            if whole in body:
                body[whole] = int(body[whole])
        url = SERPER_SEARCH_URL if params["engine"] == "search" else SERPER_URL
        response = self.post(
            url,
            {"X-API-KEY": self.api_key, "Accept": "application/json"},
            json.dumps(body).encode(),
        )
        try:
            raw = response.json()
        except ValueError:
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        message = str(raw.get("message") or "").replace(self.api_key, "[key]")[:200]
        if response.status in (401, 403):
            raise ServiceError("bad_key", "Serper refused the API key. Check SERPER_API_KEY.")
        if response.status == 429:
            raise ServiceError("rate_limited", "Serper says too many searches; try again later.")
        if not response.ok and "credit" in message.casefold():
            raise ServiceError("search_quota", "Serper says the account is out of credits.")
        if not response.ok:
            raise ServiceError("search_failed", f"Serper: {message or f'HTTP {response.status}'}")
        raw = _scrub(raw, self.api_key)
        credits = raw.get("credits")
        self._save(params, raw, **({"credits": credits} if isinstance(credits, int) else {}))
        return self._answer(params, raw)


def parse_shopping(raw: dict[str, Any]) -> list[SearchHit]:
    """Listings from a Serper `shopping` response, duplicates dropped. Listings without a dollar
    price are left out. Serper documents no ad flag: an `ads` list, or an item with
    `"sponsored": true`, is marked sponsored."""
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for key, sponsored in (("ads", True), ("shopping", False)):
        items = raw.get(key)
        for i, r in enumerate(items if isinstance(items, list) else []):
            if not isinstance(r, dict) or not r.get("title"):
                continue
            price = price_cents(r.get("price"))
            if price is None:
                continue
            raw_link = str(r.get("link") or "")
            link = store_link(raw_link)
            store = str(r.get("source") or urlparse(link).hostname or "")
            product_id = str(r.get("productId") or "")
            said = [str(r.get("delivery") or "")]
            if r.get("offers"):
                said.append(f"{r['offers']} offers")
            listing = Listing(
                offer_id=make_offer_id(store, product_id or link or str(r["title"])),
                title=str(r["title"]),
                store=store,
                price_cents=price,
                url=link,
                rating=_number(r.get("rating")),
                review_count=_whole(r.get("ratingCount")),
                sponsored=sponsored or r.get("sponsored") is True,
                snippet="; ".join(s for s in said if s)[:300],
                image_url=https_image_url(r.get("imageUrl") or r.get("image")),
            )
            if listing.offer_id in seen:
                continue
            seen.add(listing.offer_id)
            hits.append(
                SearchHit(
                    listing=listing,
                    product_id=product_id,
                    product_link="" if link else raw_link,  # Google's page, when not the store's
                    offers_token="" if link else web_token(listing.title, store),
                    position=_whole(r.get("position")) or i + 1,
                )
            )
    return hits


def main(argv: Sequence[str] | None = None) -> int:
    """Smoke test with a real key: prints the parsed listings and saves the raw response."""
    parser = argparse.ArgumentParser(description="Search Google Shopping through Serper")
    parser.add_argument("query")
    parser.add_argument("--page", type=int, default=1)
    parser.add_argument(
        "--offers",
        action="store_true",
        help="Also find the store's page for the first listing without one (one more credit)",
    )
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    args = parser.parse_args(argv)
    client = SerperSearch.from_env(cache_dir=args.cache)
    if client is None:
        parser.error(MISSING_KEY)
    hits = client.search(args.query, args.page)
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
    print(f"\nBilled calls this run: {client.billed}. Raw responses: {args.cache}/serper/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
