"""A small hand-written shopping store, to build and test against without a built index.

`FakeShoppingStore` is a `ShoppingStore` (steward.shopping.store) whose products live in its own
state: seed it with `products`, each a full `Product` with its store policy. Search matches every
keyword against a product's title, brand, category and tags, in catalog order. No tax or fees.
Everything else (quotes, checkout, delivery, cancel, returns, price adjustments) is the shared
store behavior, the same as the catalog store's.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from steward.sandbox.world import ServiceError
from steward.shopping.backend import PAGE_SIZE
from steward.shopping.models import Listing, Product, SearchPage
from steward.shopping.store import ShoppingStore, ShoppingStoreState, lowest_price


class FakeShoppingState(ShoppingStoreState):
    products: list[Product] = Field(default_factory=list)


class FakeShoppingStore(ShoppingStore):
    kind = "fake-shop"
    State = FakeShoppingState
    state: FakeShoppingState
    ORDER_PREFIX = "fs"

    def search(
        self,
        query: str,
        max_price_cents: int | None = None,
        store: str | None = None,
        sort: Literal["relevance", "price"] = "relevance",
        page: int = 1,
    ) -> SearchPage:
        words = query.casefold().split()
        hits = []
        for p in self.state.products:
            text = " ".join([p.title, p.brand, p.category, *p.tags]).casefold()
            price = lowest_price(p)
            if not all(w in text for w in words):
                continue
            if max_price_cents is not None and price > max_price_cents:
                continue
            if store is not None and p.store != store:
                continue
            hits.append((p, price))
        if not hits:
            raise ServiceError("no_results", f"nothing matches {query!r}")
        if sort == "price":
            hits.sort(key=lambda hit: (hit[1], hit[0].offer_id))
        start = (page - 1) * PAGE_SIZE
        listings = [
            Listing(
                offer_id=p.offer_id,
                title=p.title,
                store=p.store,
                price_cents=price,
                url=p.url,
                rating=p.rating,
                review_count=p.review_count,
            )
            for p, price in hits[start : start + PAGE_SIZE]
        ]
        return SearchPage(listings=listings, page=page, has_more=len(hits) > start + PAGE_SIZE)

    def product(self, offer_id: str) -> Product:
        for p in self.state.products:
            if p.offer_id == offer_id:
                return p
        raise ServiceError("unknown_offer", f"no offer {offer_id!r}")

    def set_price(self, offer_id: str, variant_id: str, price_cents: int) -> None:
        """For tests: change a variant's price."""
        self._variant(self.product(offer_id), variant_id).price_cents = price_cents
