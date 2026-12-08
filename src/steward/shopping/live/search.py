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

`STEWARD_SERPAPI_MONTHLY_CAP` (a whole number; unset means no cap) caps SerpApi's billed searches
in a calendar month (UTC), counted from this month's lines in the cache's `usage.jsonl`. The search
that would pass it is refused with `search_quota` before it is sent.

`SearchProvider` is what every provider offers (this one, `serper.SerperSearch` and
`searchapi.SearchApiSearch`), and `CachedSearch` is the day cache they share.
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
from typing import Any, Protocol
from urllib.parse import parse_qs, urlencode, urlparse

from pydantic import BaseModel

from steward.sandbox.world import ServiceError
from steward.shopping.live.http import Fetch, fetch
from steward.shopping.live.models import https_image_url, make_offer_id, price_cents
from steward.shopping.models import Listing

SERPAPI_URL = "https://serpapi.com/search.json"
KEY_ENV = "SERPAPI_API_KEY"
MISSING_KEY = (
    f"No SerpApi key. Put {KEY_ENV}=... in .env (serpapi.com, Dashboard, Your Private API Key) "
    "and run with `uv run --env-file .env ...`."
)
CAP_ENV = "STEWARD_SERPAPI_MONTHLY_CAP"
NO_RESULTS = "hasn't returned any results"
DEFAULT_CACHE = Path("runs/shopping-cache")
WEB_TOKEN = "web:"  # an offers token answered by a web search for the store's page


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


Record = Callable[[dict[str, str], dict[str, Any]], None]


class SearchProvider(Protocol):
    """What `LiveBackend` and the capture command use, whichever provider answers."""

    provider: str  # "serpapi", "serper" or "searchapi": the cache folder and the manifest's name
    billed: int  # billed calls in this process
    record: Record | None  # called with (request, response) for every answer, cached or not

    def search(self, query: str) -> list[SearchHit]: ...
    def offers(self, token: str) -> list[StoreOffer]: ...
    def search_request(self, query: str) -> dict[str, str]: ...
    def offers_request(self, token: str) -> dict[str, str]: ...
    def would_bill(self, params: dict[str, str]) -> bool: ...
    def handles(self, token: str) -> bool: ...


class CachedSearch:
    """The day cache every provider shares: `<cache>/<provider>/<day>/<engine>-<hash>.json`, and
    one line in `<cache>/<provider>/usage.jsonl` per billed call. Never holds a key."""

    provider = ""
    cache_dir: Path | None
    clock: Callable[[], datetime]
    record: Record | None
    billed: int

    def would_bill(self, params: dict[str, str]) -> bool:
        """Whether this request would be billed (it isn't in today's cache)."""
        return self._cached(params) is None

    def _cached(self, params: dict[str, str]) -> dict[str, Any] | None:
        path = self._cache_path(params)
        if path is None or not path.exists():
            return None
        try:
            return json.loads(path.read_text())["response"]
        except (ValueError, KeyError, TypeError):
            return None  # a damaged cache file is a miss: search again and rewrite it

    def _answer(self, params: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        if self.record is not None:
            self.record(params, body)
        return body

    def _save(self, params: dict[str, str], body: dict[str, Any], **usage: Any) -> None:
        """Count one billed call and cache its (scrubbed) response."""
        self.billed += 1
        path = self._cache_path(params)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"request": params, "fetched_at": self.clock().isoformat(), "response": body}
        # Written whole or not at all, so a crash or a second chat never leaves half a file.
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(record, indent=1))
        os.replace(tmp, path)
        with (path.parent.parent / "usage.jsonl").open("a") as f:
            f.write(json.dumps({"at": self.clock().isoformat(), **params, **usage}) + "\n")

    def _cache_path(self, params: dict[str, str]) -> Path | None:
        if self.cache_dir is None:
            return None
        # "Merino Socks" and "merino socks" are one search.
        same = {k: v.casefold() if k == "q" else v for k, v in params.items()}
        key = hashlib.sha256(json.dumps(same, sort_keys=True).encode()).hexdigest()[:16]
        day = self.clock().astimezone(UTC).date().isoformat()
        return self.cache_dir / self.provider / day / f"{params['engine']}-{key}.json"

    def month_billed(self) -> int:
        """Billed calls this calendar month (UTC), from the cache's usage files; without a cache,
        this process's count."""
        if self.cache_dir is None:
            return self.billed
        month = self.clock().astimezone(UTC).strftime("%Y-%m")
        count = 0
        for usage in sorted((self.cache_dir / self.provider).glob("**/usage.jsonl")):
            for line in usage.read_text().splitlines():
                try:
                    at = datetime.fromisoformat(json.loads(line)["at"])
                except (ValueError, KeyError, TypeError):
                    continue
                if at.tzinfo is None:
                    at = at.replace(tzinfo=UTC)
                count += at.astimezone(UTC).strftime("%Y-%m") == month
        return count


def monthly_cap_from_env() -> int | None:
    raw = os.environ.get(CAP_ENV, "").strip()
    if not raw:
        return None
    try:
        cap = int(raw)
    except ValueError:
        raise ValueError(f"{CAP_ENV}={raw!r}: use a whole number of searches") from None
    if cap < 0:
        raise ValueError(f"{CAP_ENV}={raw!r}: use a number of searches, 0 or more")
    return cap


class SerpApiSearch(CachedSearch):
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
        monthly_cap: int | None = None,
    ) -> None:
        if not api_key:
            raise ValueError(MISSING_KEY)
        self.api_key = api_key
        self.fetch = fetch
        self.monthly_cap = monthly_cap  # billed searches allowed this month; None: no cap
        self.cache_dir = cache_dir
        self.clock = clock
        self.country = country
        self.language = language
        self.location = location
        self.billed = 0  # searches SerpApi charged for in this process
        # Called with (request, response) for every answer, cached or not: the capture command
        # uses it to keep each raw response with the capture. The response has no key in it.
        self.record: Record | None = None

    @classmethod
    def from_env(cls, **kwargs: Any) -> SerpApiSearch | None:
        """A client when the key is set, else None. The monthly cap comes from the env too."""
        key = os.environ.get(KEY_ENV, "").strip()
        kwargs.setdefault("monthly_cap", monthly_cap_from_env())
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

    def handles(self, token: str) -> bool:
        """SerpApi's own offers tokens, not web-search ones."""
        return bool(token) and not token.startswith(WEB_TOKEN)

    def _get(self, params: dict[str, str]) -> dict[str, Any]:
        cached = self._cached(params)
        if cached is not None:
            return self._answer(params, cached)
        if self.monthly_cap is not None:
            used = self.month_billed()
            if used >= self.monthly_cap:
                raise ServiceError(
                    "search_quota",
                    f"SerpApi's monthly cap ({CAP_ENV}={self.monthly_cap}) is reached: {used} "
                    "billed searches this month. Use another provider or raise the cap.",
                )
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
            message = error.replace(self.api_key, "[key]")[:200]
            raise ServiceError("search_failed", f"SerpApi: {message or f'HTTP {response.status}'}")
        body = _scrub(body, self.api_key)
        self._save(params, body)
        return self._answer(params, body)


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
                image_url=https_image_url(
                    r.get("thumbnail") or r.get("image") or r.get("serpapi_thumbnail")
                ),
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


# --- Store links by web search (Serper, SearchAPI.io) ---------------------------------------------
# Providers without an offers call find a listing's store page with one web search for
# "<title> <store>", taking the first result on the store's own domain. Their listings carry a
# `web:` token for it, so `offers(token)` works the same for every provider.


def web_token(title: str, store: str) -> str:
    """The offers token for a listing with no store link, or "" when there's nothing to search."""
    title, store = " ".join(title.split()), " ".join(store.split())
    return f"{WEB_TOKEN}{json.dumps([title, store])}" if title and store else ""


def read_web_token(token: str) -> tuple[str, str] | None:
    """(title, store) from a `web_token`, or None for any other token."""
    if not token.startswith(WEB_TOKEN):
        return None
    try:
        title, store = json.loads(token[len(WEB_TOKEN) :])
    except (ValueError, TypeError):
        return None
    return (str(title), str(store)) if title and store else None


def web_query(title: str, store: str) -> str:
    return " ".join(f"{title} {store}".split())[:200]


def store_page(links: Sequence[str], store: str) -> str:
    """The first link on the store's own site ("Best Buy": bestbuy.com), or ""."""
    for link in links:
        url = store_link(str(link or ""))
        if url and domain_matches_store(url, store):
            return url
    return ""


def domain_matches_store(url: str, store: str) -> bool:
    """A loose match of a link's domain with a store name: "Walmart - Seller" and walmart.com,
    "Dick's Sporting Goods" and dickssportinggoods.com, "The Home Depot" and homedepot.com,
    "Amazon.com" and amazon.co.uk. Short names (under 5 letters) must match a label exactly."""
    want = _name_key(store)
    host = (urlparse(url).hostname or "").casefold().removeprefix("www.")
    labels = host.split(".")[:-1]  # without the top-level domain
    if labels and labels[-1] in ("co", "com") and len(labels) > 1:
        labels = labels[:-1]  # amazon.co.uk, amazon.com.au
    if not want or not labels:
        return False
    names = [re.sub(r"[^a-z0-9]", "", x) for x in [*labels, "".join(labels)]]
    for have in filter(None, names):
        if have == want:
            return True
        short, long = sorted((have, want), key=len)
        if len(short) >= 5 and short in long:
            return True
    return False


def _name_key(store: str) -> str:
    main = re.split(r"\s+[-\u2013|]\s+", store.strip())[0]
    main = re.sub(r"\.(com|net|org|co|us|shop|store)\b.*$", "", main, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]", "", main.casefold())


def web_offers(store: str, links: Sequence[str]) -> list[StoreOffer]:
    """The store's page from a web search's links, as an offer (no price: the page has it)."""
    url = store_page(links, store)
    return [StoreOffer(store=store, url=url)] if url else []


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
