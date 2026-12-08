"""Keyword search over Google Shopping, through Serper (serper.dev): a second provider for when
SerpApi isn't set up or has run out of searches.

One endpoint, `POST https://google.serper.dev/shopping`, with the key in an `X-API-KEY` header.
Its `shopping` items have `title`, `source` (the store), `link`, `price` ("$24.99"), `delivery`,
`offers`, `imageUrl`, `rating`, `ratingCount`, `productId` and `position`. Serper has no call for
a product's offers at several stores, so a listing whose link is Google's own page has no store
link (`offers` returns nothing).

Field names follow Serper's homepage examples and an unofficial reference; Serper publishes no
schema. `tests/fixtures/shopping/serper_shopping_handmade.json` is written by hand from them, so
the first run with a real key is a check: `python -m steward.shopping.live.serper "merino socks"`
prints what it parsed and saves the raw response in the cache.

Responses are cached on disk the same way as SerpApi's (`runs/shopping-cache/serper/<day>/`),
with `usage.jsonl` counting billed searches. The key is sent only in the header: it never goes
into a URL, the cache, a record or an error message.

`search_from_env` picks the provider from `.env` (`STEWARD_SEARCH_PROVIDER`). With `auto`, it
searches SerpApi first and moves to Serper, for the rest of the process, when SerpApi refuses the
key, is out of searches or can't be reached.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from steward.sandbox.world import ServiceError
from steward.shopping.live.http import MAX_BYTES, USER_AGENT, Response, check_url
from steward.shopping.live.models import make_offer_id, price_cents
from steward.shopping.live.search import (
    DEFAULT_CACHE,
    SearchHit,
    SerpApiSearch,
    StoreOffer,
    _number,
    _scrub,
    _whole,
    store_link,
)
from steward.shopping.models import Listing

SERPER_URL = "https://google.serper.dev/shopping"
KEY_ENV = "SERPER_API_KEY"
PROVIDER_ENV = "STEWARD_SEARCH_PROVIDER"
PROVIDERS = ("serpapi", "serper", "auto")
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


class SerperSearch:
    """The same calls as `SerpApiSearch`: `search`, `offers` (always empty), `search_request`,
    `would_bill`, `billed` and `record`."""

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
        self.billed = 0  # searches Serper charged for in this process
        # Called with (request, response) for every answer, cached or not. No key in either.
        self.record: Callable[[dict[str, str], dict[str, Any]], None] | None = None

    @classmethod
    def from_env(cls, **kwargs: Any) -> SerperSearch | None:
        """A client when the key is set, else None."""
        key = os.environ.get(KEY_ENV, "").strip()
        return cls(key, **kwargs) if key else None

    def search(self, query: str, page: int = 1) -> list[SearchHit]:
        """Every listing Google returns for `query` on `page`: one billed search per day."""
        return parse_shopping(self._get(self.search_request(query, page)))

    def offers(self, token: str) -> list[StoreOffer]:
        """Serper has no product-offers call, so there's never anything to add."""
        return []

    def search_request(self, query: str, page: int = 1) -> dict[str, str]:
        params = {"engine": "shopping", "q": " ".join(query.split())}
        params |= {"gl": self.country, "hl": self.language, "num": str(self.num), "page": str(page)}
        if self.location:
            params["location"] = self.location
        return params

    def would_bill(self, params: dict[str, str]) -> bool:
        """Whether this request would cost a Serper search (it isn't in today's cache)."""
        return self._cached(params) is None

    def _cached(self, params: dict[str, str]) -> dict[str, Any] | None:
        path = self._cache_path(params)
        if path is None or not path.exists():
            return None
        try:
            return json.loads(path.read_text())["response"]
        except (ValueError, KeyError, TypeError):
            return None  # a damaged cache file is a miss: search again and rewrite it

    def _get(self, params: dict[str, str]) -> dict[str, Any]:
        cached = self._cached(params)
        if cached is not None:
            if self.record is not None:
                self.record(params, cached)
            return cached
        body: dict[str, Any] = {k: v for k, v in params.items() if k != "engine"}
        body |= {"num": int(params["num"]), "page": int(params["page"])}
        response = self.post(
            SERPER_URL,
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
            raise ServiceError("rate_limited", "Serper says the account is out of credits.")
        if not response.ok:
            raise ServiceError("search_failed", f"Serper: {message or f'HTTP {response.status}'}")
        self.billed += 1
        raw = _scrub(raw, self.api_key)
        path = self._cache_path(params)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            record = {"request": params, "fetched_at": self.clock().isoformat(), "response": raw}
            # Written whole or not at all, so a crash or a second chat never leaves half a file.
            tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(record, indent=1))
            os.replace(tmp, path)
            with (path.parent.parent / "usage.jsonl").open("a") as f:
                f.write(json.dumps({"at": self.clock().isoformat(), **params}) + "\n")
        if self.record is not None:
            self.record(params, raw)
        return raw

    def _cache_path(self, params: dict[str, str]) -> Path | None:
        # The same keying as SerpApiSearch's, under this provider's folder.
        if self.cache_dir is None:
            return None
        same = {k: v.casefold() if k == "q" else v for k, v in params.items()}
        key = hashlib.sha256(json.dumps(same, sort_keys=True).encode()).hexdigest()[:16]
        day = self.clock().astimezone(UTC).date().isoformat()
        return self.cache_dir / self.provider / day / f"{params['engine']}-{key}.json"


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
            )
            if listing.offer_id in seen:
                continue
            seen.add(listing.offer_id)
            hits.append(
                SearchHit(
                    listing=listing,
                    product_id=product_id,
                    product_link="" if link else raw_link,  # Google's page, when not the store's
                    position=_whole(r.get("position")) or i + 1,
                )
            )
    return hits


# --- Choosing a provider -------------------------------------------------------------------------

# Errors that mean SerpApi can't search now, so `auto` moves to Serper.
_FALL_BACK = {"bad_key", "rate_limited", "unreachable"}
_SWITCHED = threading.Event()  # set once `auto` has moved to Serper: stays for the process
_SWITCH_LOCK = threading.Lock()


def _should_fall_back(e: ServiceError) -> bool:
    return e.code in _FALL_BACK or "out of searches" in e.message.casefold()


class FallbackSearch:
    """SerpApi until it fails for good (refused key, out of searches, unreachable), then Serper
    for the rest of the process. Same calls as either client."""

    def __init__(
        self,
        primary: SerpApiSearch,
        backup: SerperSearch,
        switched: threading.Event | None = None,
    ) -> None:
        self.primary = primary
        self.backup = backup
        self.switched = _SWITCHED if switched is None else switched

    @property
    def active(self) -> SerpApiSearch | SerperSearch:
        return self.backup if self.switched.is_set() else self.primary

    @property
    def provider(self) -> str:
        return self.active.provider

    @property
    def billed(self) -> int:
        return self.primary.billed + self.backup.billed

    @property
    def record(self) -> Callable[[dict[str, str], dict[str, Any]], None] | None:
        return self.primary.record

    @record.setter
    def record(self, hook: Callable[[dict[str, str], dict[str, Any]], None] | None) -> None:
        self.primary.record = hook
        self.backup.record = hook

    def search(self, query: str) -> list[SearchHit]:
        if not self.switched.is_set():
            try:
                return self.primary.search(query)
            except ServiceError as e:
                if not _should_fall_back(e):
                    raise
                self._switch(e)
        return self.backup.search(query)

    def offers(self, token: str) -> list[StoreOffer]:
        """Offers tokens come from SerpApi listings; after the switch there's nowhere to ask."""
        if self.switched.is_set():
            return []
        try:
            return self.primary.offers(token)
        except ServiceError as e:
            if not _should_fall_back(e):
                raise
            self._switch(e)
            return []

    def search_request(self, query: str) -> dict[str, str]:
        return self.active.search_request(query)

    def would_bill(self, params: dict[str, str]) -> bool:
        return self.active.would_bill(params)

    def _switch(self, e: ServiceError) -> None:
        with _SWITCH_LOCK:
            if self.switched.is_set():
                return
            self.switched.set()
        print(f"search: SerpApi failed ({e.code}); using Serper from now on", file=sys.stderr)


def search_from_env(
    cache_dir: Path | None = DEFAULT_CACHE,
) -> SerpApiSearch | SerperSearch | FallbackSearch | None:
    """The search client `.env` asks for, or None when its key isn't set.

    `STEWARD_SEARCH_PROVIDER`: `serpapi`, `serper`, or `auto` (SerpApi, then Serper if it fails).
    Unset, it's SerpApi when its key is set, else Serper when that key is set.
    """
    choice = os.environ.get(PROVIDER_ENV, "").strip().casefold()
    if choice and choice not in PROVIDERS:
        raise ValueError(f"{PROVIDER_ENV}={choice!r}: use one of {', '.join(PROVIDERS)}")
    serpapi = SerpApiSearch.from_env(cache_dir=cache_dir) if choice != "serper" else None
    serper = SerperSearch.from_env(cache_dir=cache_dir) if choice != "serpapi" else None
    if choice == "auto" and serpapi is not None and serper is not None:
        return FallbackSearch(serpapi, serper)
    return serpapi or serper


def main(argv: Sequence[str] | None = None) -> int:
    """Smoke test with a real key: prints the parsed listings and saves the raw response."""
    parser = argparse.ArgumentParser(description="Search Google Shopping through Serper")
    parser.add_argument("query")
    parser.add_argument("--page", type=int, default=1)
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
    print(f"\nBilled searches this run: {client.billed}. Raw responses: {args.cache}/serper/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
