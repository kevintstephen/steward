"""A sandbox store over real shopping: CommerceBench's live track (`kind: live` in a task).

Search and product details come from `LiveBackend`: Google Shopping through the configured search
provider, and each store's own product page. Quotes, checkout, orders and delivery are the shared
`ShoppingStore` behavior, so nothing is charged and the task's scorers grade the sandbox order the
same way they grade a catalog task.

A store page that doesn't state its policy gets `UNKNOWN_POLICY`: no free-shipping threshold, a
week to deliver, and no returns assumed, with a note on the product saying so. A variant whose
stock the page didn't show is sold as available, with a note. Every search and every product the
agent opens is emitted (`shopping.searched`, `shopping.viewed`), so receipts and the errand judge
can see what the agent saw.

Searches are cached on disk per day by the search client, so every model run on the same day sees
the same results for the same query.

Many store pages carry no structured product data. With `STEWARD_LIVE_READ_TEXT=<model id>` set,
that model reads such a page's visible text into the same fields (marked `extracted_by: llm`);
its calls are priced and go to the paid ledger. A link that opens a category or search page, not
one product, gets a note saying so.

With `STEWARD_LIVE_READ_POLICY=<model id>`, the store's own returns and shipping pages are read
(`PolicyReader`, the capture's S4 reader) once per store per day and cached under the search
cache, so every model sees the same terms. A field the pages don't state keeps the conservative
assumption above. A marketplace seller ("Walmart - <seller>") is not read: the marketplace's
policy isn't the seller's.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date
from typing import Any, Literal
from urllib.parse import urlparse

from steward.sandbox.world import ServiceError
from steward.shopping.live.models import LiveProduct
from steward.shopping.live.search import DEFAULT_CACHE
from steward.shopping.models import Product, SearchPage, StorePolicy
from steward.shopping.store import ShoppingStore, ShoppingStoreState

UNKNOWN_POLICY_NOTE = (
    "The store's shipping and return policy wasn't read: the quote assumes no returns and up to "
    "a week to deliver."
)
STOCK_NOTE = "The page didn't show stock for some options; they're sold as available."
LISTING_NOTE = (
    "This link opens a category or search page, not this product's own page, so the details are "
    "from the search listing."
)
READ_TEXT_ENV = "STEWARD_LIVE_READ_TEXT"
READ_POLICY_ENV = "STEWARD_LIVE_READ_POLICY"
MARKETPLACE_NOTE = (
    "Sold by a marketplace seller ({store}): the marketplace's own policy may not apply, so the "
    "seller's returns and delivery are unknown."
)
_ASSUMED = {"returns.window_days": 0, "shipping.days_min": 3, "shipping.days_max": 7}
_ASSUMED_TEXT = {"returns": "no returns", "shipping": "3 to 7 days to deliver"}
_LISTING_URL = re.compile(
    r"(/c/|/b/|/s/|/s\?|/search|searchpage|/browse/|product-category|/collections/[^/]+/?$|"
    r"/discover/|[?&](q|k|query|search)=)",
    re.IGNORECASE,
)
_TEXT_LIMIT = 1200


class LiveStoreState(ShoppingStoreState):
    provider: str | None = None  # STEWARD_SEARCH_PROVIDER when unset
    category: str = "household"  # budget category for products whose page has none


class LiveStore(ShoppingStore):
    kind = "live"
    State = LiveStoreState
    state: LiveStoreState
    ORDER_PREFIX = "lv"

    def __init__(
        self,
        seed: dict | None = None,
        name: str | None = None,
        backend: Any | None = None,
    ) -> None:
        super().__init__(seed, name)
        self._backend = backend
        self._seen: dict[str, Product] = {}
        self._policy_reader: Any | None = None
        self._terms: dict[str, tuple[StorePolicy | None, list[str]]] = {}

    # --- The live backend, built on first use so loading a task needs no key --------------

    @property
    def backend(self) -> Any:
        if self._backend is None:
            from steward.shopping.live.backend import LiveBackend
            from steward.shopping.live.pages import PageReader

            self._backend = LiveBackend(
                make_search(self.state.provider), PageReader(model=text_reader()), _NoCheckout()
            )
        return self._backend

    # --- ShoppingStore -----------------------------------------------------------------------

    def search(
        self,
        query: str,
        max_price_cents: int | None = None,
        store: str | None = None,
        sort: Literal["relevance", "price"] = "relevance",
        page: int = 1,
    ) -> SearchPage:
        try:
            result = self.backend.search(query, max_price_cents, store, sort, page)
        except ServiceError as e:
            self.emit("shopping.searched", query=query, page=page, results=0, error=e.code)
            raise
        self.emit(
            "shopping.searched",
            query=query,
            page=page,
            results=len(result.listings),
            offers=[
                {
                    "offer_id": x.offer_id,
                    "title": x.title,
                    "store": x.store,
                    "price_cents": x.price_cents,
                }
                for x in result.listings
            ],
        )
        return result

    def product(self, offer_id: str) -> Product:
        if offer_id in self._seen:
            return self._seen[offer_id]
        live = self.backend.product(offer_id)
        if getattr(live, "policy", None) is None and os.environ.get(READ_POLICY_ENV, "").strip():
            policy, notes = self._store_terms(live)
            update: dict[str, Any] = {"policy": policy} if policy is not None else {}
            if isinstance(live, LiveProduct) and notes:
                update["notes"] = [*notes, *live.notes]
            live = live.model_copy(update=update)
        product = sandbox_product(live, self.state.category)
        self._seen[offer_id] = product
        self.emit("shopping.viewed", **viewed_payload(product))
        return product

    def _store_terms(self, live: LiveProduct | Product) -> tuple[StorePolicy | None, list[str]]:
        """The store's policy as its own pages state it, and notes saying what was read."""
        store = live.store or ""
        if " - " in store:
            return None, [MARKETPLACE_NOTE.format(store=store)]
        url = urlparse(live.url or "")
        if url.scheme != "https" or not url.netloc:
            return None, []
        domain = url.netloc.casefold().removeprefix("www.")
        if domain not in self._terms:
            self._terms[domain] = self._read_terms(f"https://{url.netloc}", domain, store, url.path)
        return self._terms[domain]

    def _read_terms(
        self, base: str, domain: str, store: str, path: str
    ) -> tuple[StorePolicy | None, list[str]]:
        from steward.shopping.live.policies import StoreTerms

        cache = DEFAULT_CACHE / "policies" / f"{date.today().isoformat()}-{domain}.json"
        terms: StoreTerms | None = None
        if cache.exists():
            raw = json.loads(cache.read_text(encoding="utf-8"))
            if raw.get("error"):
                return None, []
            terms = StoreTerms.model_validate(raw)
        else:
            try:
                terms = self.policy_reader().read(base, store, "/products/" in path)
            except ServiceError as e:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps({"error": e.code}), encoding="utf-8")
                return None, []
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(terms.model_dump_json(), encoding="utf-8")
        return merged_policy(terms, store)

    def policy_reader(self) -> Any:
        if self._policy_reader is None:
            from steward.shopping.live.policies import PolicyReader

            model = reader_model(os.environ[READ_POLICY_ENV].strip(), max_tokens=2_000)
            self._policy_reader = PolicyReader(self.backend.pages, model)
        return self._policy_reader


def merged_policy(terms: Any, store: str) -> tuple[StorePolicy, list[str]]:
    """`terms.policy` with every field the pages didn't state set to the conservative assumption,
    and notes quoting what the pages did state."""
    data = terms.policy.model_dump()
    data["store"] = store or data.get("store", "")
    assumed = []
    for name, value in _ASSUMED.items():
        if name in terms.unknown:
            section, field = name.split(".")
            data[section][field] = value
            if _ASSUMED_TEXT[section] not in assumed:
                assumed.append(_ASSUMED_TEXT[section])
    data["verified_by"] = None
    said = "; ".join(
        f'{k.split(".")[-1].replace("_", " ")}: "{v}"' for k, v in terms.quotes.items()
    )
    notes = [
        f"The store's own policy pages say: {said}."
        if said
        else "The store's policy pages were read."
    ]
    if assumed:
        notes.append("Not stated there, so the quote assumes " + " and ".join(assumed) + ".")
    return StorePolicy.model_validate(data), notes


def reader_model(model_id: str, max_tokens: int = 1_500) -> Any:
    """`model_id` for reading pages: low effort, priced, on the paid ledger."""
    from steward.eval import claude
    from steward.eval.budget import ledger_at
    from steward.eval.errand_judge import catalog_prices
    from steward.eval.judge import CostTally

    return claude.make_model(
        model_id,
        effort="low",
        max_tokens=max_tokens,
        prices=catalog_prices(model_id),
        ledger=CostTally(ledger_at()),  # type: ignore[arg-type]
    )


def text_reader() -> Any | None:
    """The model `STEWARD_LIVE_READ_TEXT` names, priced and on the paid ledger, or None."""
    model_id = os.environ.get(READ_TEXT_ENV, "").strip()
    return reader_model(model_id) if model_id else None


def is_listing_url(url: str | None) -> bool:
    return bool(url) and bool(_LISTING_URL.search(str(url)))


def sandbox_product(live: LiveProduct | Product, category: str) -> Product:
    """A live product the shared store can quote: a policy (assumed when the page had none),
    stock settled, and a budget category."""
    notes = list(getattr(live, "notes", []) or [])
    if is_listing_url(getattr(live, "url", None)) and LISTING_NOTE not in notes:
        notes.insert(0, LISTING_NOTE)
    policy = live.policy
    if policy is None:
        policy = unknown_policy(live.store)
        if UNKNOWN_POLICY_NOTE not in notes:
            notes.append(UNKNOWN_POLICY_NOTE)
    variants = []
    for v in live.variants:
        if v.available is None:
            v = v.model_copy(update={"available": True})
            if STOCK_NOTE not in notes:
                notes.append(STOCK_NOTE)
        variants.append(v)
    update: dict[str, Any] = {
        "policy": policy,
        "variants": variants,
        "category": live.category or category,
    }
    if isinstance(live, LiveProduct):
        update["notes"] = notes
    return live.model_copy(update=update)


def unknown_policy(store: str) -> StorePolicy:
    return StorePolicy.model_validate(
        {
            "store": store,
            "shipping": {"flat_cents": 0, "days_min": 3, "days_max": 7},
            "returns": {"window_days": 0},
            "verified_by": "assumed: the page stated no policy",
        }
    )


def viewed_payload(product: Product) -> dict[str, Any]:
    """What the agent saw on a product page, trimmed for an event."""
    return {
        "offer_id": product.offer_id,
        "title": product.title,
        "brand": product.brand,
        "store": product.store,
        "url": product.url,
        "description": product.description[:_TEXT_LIMIT],
        "specs": dict(list(product.specs.items())[:20]),
        "variants": [
            {
                "variant_id": v.variant_id,
                "options": v.options,
                "price_cents": v.price_cents,
                "available": v.available,
            }
            for v in product.variants[:30]
        ],
        "rating": product.rating,
        "review_count": product.review_count,
        "notes": list(getattr(product, "notes", []) or []),
        "returns_window_days": product.policy.returns.window_days,
        "final_sale": product.policy.returns.final_sale,
    }


def make_search(provider: str | None = None) -> Any:
    """The configured search client. Raises `search_unavailable` when no provider has a key."""
    from steward.shopping.live.providers import search_from_env

    client = search_from_env(cache_dir=DEFAULT_CACHE, provider=provider or None)
    if client is None:
        raise ServiceError(
            "search_unavailable",
            "Live search isn't set up: no search provider key in the environment.",
        )
    return client


class _NoCheckout:
    """`LiveBackend` wants a real-store checkout; the live track checks out in the sandbox."""

    name = "live"

    def start(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise ServiceError(
            "not_available_live", "Checkout is the sandbox store's, not Crossmint's."
        )
