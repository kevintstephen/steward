"""Keyword search over Google Shopping, through SerpApi.

Two SerpApi engines:
- `google_shopping`: a search's listings (title, store, price, rating, delivery).
- `google_immersive_product`: one product's offers at several stores, each with a link to the
  store's own page. Listings often carry only a token for this call, not a store link.

Field names follow SerpApi's documentation as we read it. The fixtures in
`tests/fixtures/shopping/` are written from those docs, so the first run with a real key is a
check: `python -m steward.shopping.live.search "merino socks" --offers` prints what it parsed
and saves the raw responses in the cache, which can replace the fixtures.

Each response is cached on disk by engine, request and day, so reruns that day cost nothing;
`usage.jsonl` in the cache counts the searches SerpApi billed. The API key never goes into the
cache, and it is scrubbed from responses before they are saved.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from pydantic import BaseModel

from steward.sandbox.world import ServiceError
from steward.shopping.live.http import Fetch, fetch
from steward.shopping.live.models import make_offer_id, price_cents
from steward.shopping.models import Listing

SERPAPI_URL = "https://serpapi.com/search.json"
KEY_ENV = "SERPAPI_API_KEY"
MISSING_KEY = (
    f"No SerpApi key. Put {KEY_ENV}=... in .env (serpapi.com, Dashboard, Your Private API Key) "
    "and run with `uv run --env-file .env ...`."
)
NO_RESULTS = "hasn't returned any results"
DEFAULT_CACHE = Path("runs/shopping-cache")


class SearchHit(BaseModel):
    """A listing, plus what's needed to find the store's own page for it."""

    listing: Listing
    product_id: str = ""  # Google's product id
    product_link: str = ""  # Google's product page, not the store's
    offers_token: str = ""  # for google_immersive_product
    position: int = 0


class StoreOffer(BaseModel):
    """One store's offer for a product, from Google's product page."""

    store: str
    url: str
    price_cents: int | None = None
    total_cents: int | None = None  # when Google shows a total with shipping and tax
    shipping: str = ""
    details: str = ""
    rating: float | None = None
    review_count: int | None = None


class SerpApiSearch:
    provider = "serpapi"

    def __init__(
        self,
        api_key: str,
        fetch: Fetch = fetch,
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
        self.billed = 0  # searches SerpApi charged for in this process
        # Called with (request, response) for every answer, cached or not: the capture command
        # uses it to keep each raw response with the capture. The response has no key in it.
        self.record: Callable[[dict[str, str], dict[str, Any]], None] | None = None

    @classmethod
    def from_env(cls, **kwargs: Any) -> SerpApiSearch | None:
        """A client when the key is set, else None."""
        key = os.environ.get(KEY_ENV, "").strip()
        return cls(key, **kwargs) if key else None

    def search(self, query: str) -> list[SearchHit]:
        """Every listing Google returns for `query`: one billed search per query per day."""
        return parse_shopping(self._get(self.search_request(query)))

    def offers(self, token: str) -> list[StoreOffer]:
        """A product's offers at several stores, with links to each store's page."""
        return parse_offers(self._get(self.offers_request(token)))

    def search_request(self, query: str) -> dict[str, str]:
        params = {"engine": "google_shopping", "q": " ".join(query.split())}
        params |= {"gl": self.country, "hl": self.language}
        if self.location:
            params["location"] = self.location
        return params

    def offers_request(self, token: str) -> dict[str, str]:
        return {"engine": "google_immersive_product", "page_token": token}

    def would_bill(self, params: dict[str, str]) -> bool:
        """Whether this request would cost a SerpApi search (it isn't in today's cache)."""
        cached = self._cached(params)
        return cached is None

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
        path = self._cache_path(params)
        url = f"{SERPAPI_URL}?{urlencode({**params, 'api_key': self.api_key})}"
        response = self.fetch(url, {"Accept": "application/json"})
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if response.status == 401:
            raise ServiceError("bad_key", "SerpApi refused the API key. Check SERPAPI_API_KEY.")
        if response.status == 429:
            raise ServiceError("rate_limited", "SerpApi says too many searches; try again later.")
        error = str(body.get("error") or "")
        if error and NO_RESULTS in error:
            body = {**body, "shopping_results": []}
        elif error or not response.ok:
            raise ServiceError("search_failed", f"SerpApi: {error or f'HTTP {response.status}'}")
        self.billed += 1
        body = _scrub(body, self.api_key)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            record = {"request": params, "fetched_at": self.clock().isoformat(), "response": body}
            # Written whole or not at all, so a crash or a second chat never leaves half a file.
            tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(record, indent=1))
            os.replace(tmp, path)
            with (path.parent.parent / "usage.jsonl").open("a") as f:
                f.write(json.dumps({"at": self.clock().isoformat(), **params}) + "\n")
        if self.record is not None:
            self.record(params, body)
        return body

    def _cache_path(self, params: dict[str, str]) -> Path | None:
        if self.cache_dir is None:
            return None
        # "Merino Socks" and "merino socks" are one search.
        same = {k: v.casefold() if k == "q" else v for k, v in params.items()}
        key = hashlib.sha256(json.dumps(same, sort_keys=True).encode()).hexdigest()[:16]
        day = self.clock().astimezone(UTC).date().isoformat()
        return self.cache_dir / self.provider / day / f"{params['engine']}-{key}.json"


def parse_shopping(raw: dict[str, Any]) -> list[SearchHit]:
    """Listings from a `google_shopping` response, ads marked sponsored, duplicates dropped.
    Listings without a dollar price ("Price varies") are left out: a listing must have one."""
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for key, sponsored in (
        ("ads", True),
        ("shopping_results", False),
        ("inline_shopping_results", False),
    ):
        for i, r in enumerate(raw.get(key) or []):
            if not isinstance(r, dict) or not r.get("title"):
                continue
            price = (
                price_cents(r.get("extracted_price"))
                if r.get("extracted_price") is not None
                else price_cents(r.get("price"))
            )
            if price is None:
                continue
            link = store_link(str(r.get("link") or ""))
            store = str(r.get("source") or r.get("seller") or urlparse(link).hostname or "")
            product_id = str(r.get("product_id") or "")
            said = [str(r.get("delivery") or ""), str(r.get("snippet") or "")]
            said += [str(x) for x in r.get("extensions") or []]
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
            )
            if listing.offer_id in seen:
                continue
            seen.add(listing.offer_id)
            hits.append(
                SearchHit(
                    listing=listing,
                    product_id=product_id,
                    product_link=str(r.get("product_link") or ""),
                    offers_token=str(r.get("immersive_product_page_token") or ""),
                    position=_whole(r.get("position")) or i + 1,
                )
            )
    return hits


def parse_offers(raw: dict[str, Any]) -> list[StoreOffer]:
    """Store offers from a `google_immersive_product` response; ones with no store link are left
    out, since there's nowhere to go."""
    product = raw.get("product_results") or {}
    offers = []
    for s in product.get("stores") or raw.get("stores") or []:
        if not isinstance(s, dict):
            continue
        url = store_link(str(s.get("link") or ""))
        if not url:
            continue
        shipping = s.get("shipping")
        offers.append(
            StoreOffer(
                store=str(s.get("name") or urlparse(url).hostname or ""),
                url=url,
                price_cents=price_cents(
                    s.get("extracted_price")
                    if s.get("extracted_price") is not None
                    else s.get("price")
                ),
                total_cents=price_cents(
                    s.get("extracted_total")
                    if s.get("extracted_total") is not None
                    else s.get("total")
                ),
                shipping=str(shipping if isinstance(shipping, str) else ""),
                details="; ".join(map(str, s.get("details_and_offers") or []))[:300],
                rating=_number(s.get("rating")),
                review_count=_whole(s.get("reviews")),
            )
        )
    return offers


def store_link(link: str) -> str:
    """The store's own URL: unwraps Google's redirect links, and drops links to Google itself."""
    if not link:
        return ""
    parsed = urlparse(link)
    host = (parsed.hostname or "").casefold()
    is_google = host == "google.com" or host.endswith(".google.com") or host.startswith("google.")
    if is_google and parsed.path == "/url":
        target = (parse_qs(parsed.query).get("q") or parse_qs(parsed.query).get("url") or [""])[0]
        return store_link(target)
    if is_google or parsed.scheme not in ("http", "https"):
        return ""
    return link


def _scrub(value: Any, secret: str) -> Any:
    if isinstance(value, dict):
        return {k: _scrub(v, secret) for k, v in value.items() if k != "api_key"}
    if isinstance(value, list):
        return [_scrub(v, secret) for v in value]
    if isinstance(value, str) and secret and secret in value:
        return value.replace(secret, "[key]")
    return value


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def _whole(value: Any) -> int | None:
    """A count: 340, "340", "1,204", "2.1K" (2100), "(1.2M)"."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*([KkMm])?", str(value))
    if m is None:
        return None
    number = float(m.group(1).replace(",", ""))
    scale = {"k": 1_000, "m": 1_000_000}.get((m.group(2) or "").casefold(), 1)
    return round(number * scale)


def main(argv: Sequence[str] | None = None) -> int:
    """Smoke test with a real key: prints the parsed listings and saves the raw responses."""
    parser = argparse.ArgumentParser(description="Search Google Shopping through SerpApi")
    parser.add_argument("query")
    parser.add_argument(
        "--offers", action="store_true", help="Also look up the first result's stores"
    )
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    args = parser.parse_args(argv)
    client = SerpApiSearch.from_env(cache_dir=args.cache)
    if client is None:
        parser.error(MISSING_KEY)
    hits = client.search(args.query)
    for h in hits[:20]:
        price = "?" if h.listing.price_cents is None else f"${h.listing.price_cents / 100:,.2f}"
        flags = (" [ad]" if h.listing.sponsored else "") + ("" if h.listing.url else " [no link]")
        print(
            f"{h.position:>3}. {price:>10}  {h.listing.store[:24]:<24} {h.listing.title[:60]}{flags}"
        )
    print(f"{len(hits)} listings")
    if args.offers and hits:
        first = next((h for h in hits if h.offers_token), None)
        if first is None:
            print("No listing has an offers token.")
        else:
            print(f"\nStores for: {first.listing.title[:70]}")
            for o in client.offers(first.offers_token):
                price = "?" if o.price_cents is None else f"${o.price_cents / 100:,.2f}"
                print(f"  {price:>10}  {o.store[:24]:<24} {o.url[:80]}")
    print(f"\nBilled searches this run: {client.billed}. Raw responses: {args.cache}/serpapi/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
