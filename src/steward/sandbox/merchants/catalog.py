"""The catalog store: real products from a frozen index, sold in the sandbox (docs/shopping-design.md §7.3).

A task's seed names a built index (steward.shopping.index) and pins its sha256, so every run of the
task sees the same products:

    shop:
      kind: catalog
      index: v1                 # $STEWARD_INDEX_DIR/v1, by default data/index/v1
      index_sha256: 3f9c...     # any other catalog.db is refused
      stores: all               # or a list of store domains, to narrow the task

Search, products and store policies come from the index. Quotes, checkout, delivery, cancel,
returns and price adjustments are the shared `ShoppingStore` behavior. Tax is the state's base
sales tax from `STATE_TAX_BPS`, an approximation: no local taxes, and 0 for states not listed.

Listens for `price.changed {offer_id, price_cents, variant_id?}` from itself: the new price holds
for that variant, or for every variant of the offer when none is named.
"""

from __future__ import annotations

import hashlib
import os
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from steward.sandbox.events import Event
from steward.sandbox.orders import Address
from steward.sandbox.world import ServiceError
from steward.shopping.index import DB_NAME, CatalogIndex, Hit, select_page, to_listing
from steward.shopping.models import Product, SearchPage, lowest_price
from steward.shopping.store import ShoppingStore, ShoppingStoreState

if TYPE_CHECKING:
    from steward.sandbox.world import World

DEFAULT_INDEX_DIR = Path(__file__).parents[4] / "data" / "index"

# Base state sales tax in basis points (CA 7.25% is 725).
STATE_TAX_BPS = {
    "CA": 725,
    "FL": 600,
    "GA": 400,
    "IL": 625,
    "MA": 625,
    "MI": 600,
    "NC": 475,
    "NJ": 663,
    "NY": 400,
    "OH": 575,
    "PA": 600,
    "TX": 625,
    "WA": 650,
}


class CatalogState(ShoppingStoreState):
    index: str = Field(description="The index's folder under the index directory")
    index_sha256: str = Field(description="sha256 of the index's catalog.db, from its manifest")
    stores: Literal["all"] | list[str] = "all"
    prices: dict[str, int] = Field(
        default_factory=dict, description="Changed prices, keyed offer_id:variant_id"
    )


class CatalogStore(ShoppingStore):
    kind = "catalog"
    State = CatalogState
    state: CatalogState
    ORDER_PREFIX = "cs"

    def __init__(self, seed: dict | None = None, name: str | None = None) -> None:
        super().__init__(seed, name)
        self._index = open_index(self.state.index, self.state.index_sha256)

    def attach(self, world: World) -> None:
        super().attach(world)
        world.bus.subscribe("price.changed", self._on_price_changed)

    def search(
        self,
        query: str,
        max_price_cents: int | None = None,
        store: str | None = None,
        sort: Literal["relevance", "price"] = "relevance",
        page: int = 1,
    ) -> SearchPage:
        stores = self._stores()
        if store is not None:
            stores = {store.casefold()} if stores is None else stores & {store.casefold()}
        hits = self._index.matches(query)
        repriced = {key.partition(":")[0] for key in self.state.prices}
        changed = self._index.products([h.offer_id for h in hits if h.offer_id in repriced])
        hits = [
            Hit(h.offer_id, h.store, lowest_price(self._priced(changed[h.offer_id])))
            if h.offer_id in changed
            else h
            for h in hits
        ]
        hits, has_more = select_page(hits, query, max_price_cents, stores, sort, page)
        products = self._index.products([h.offer_id for h in hits])
        listings = [to_listing(self._priced(products[h.offer_id]), h.price_cents) for h in hits]
        return SearchPage(listings=listings, page=page, has_more=has_more)

    def product(self, offer_id: str) -> Product:
        product = self._index.product(offer_id)
        stores = self._stores()
        if stores is not None and product.store not in stores:
            raise ServiceError("unknown_offer", f"no offer {offer_id!r}")
        return self._priced(product)

    def _stores(self) -> set[str] | None:
        """The stores this task sells from, or None for all of them."""
        if self.state.stores == "all":
            return None
        return {s.casefold() for s in self.state.stores}

    def _priced(self, product: Product) -> Product:
        for variant in product.variants:
            changed = self.state.prices.get(f"{product.offer_id}:{variant.variant_id}")
            if changed is not None:
                variant.price_cents = changed
        return product

    def _tax_cents(self, subtotal_cents: int, ship_to: Address) -> int:
        bps = STATE_TAX_BPS.get(ship_to.state.upper(), 0)
        return (subtotal_cents * bps + 5_000) // 10_000

    def _on_price_changed(self, event: Event) -> None:
        if event.source != self.name:
            return
        offer_id = event.payload["offer_id"]
        variant_id = event.payload.get("variant_id")
        # The index, not self.product: a price may change at a store the task left out.
        # An offer that isn't in the index at all is a mistake in the task, and raises.
        variants = self._index.product(offer_id).variants
        variant_ids = [variant_id] if variant_id else [v.variant_id for v in variants]
        for vid in variant_ids:
            self.state.prices[f"{offer_id}:{vid}"] = event.payload["price_cents"]


def index_dir() -> Path:
    return Path(os.environ.get("STEWARD_INDEX_DIR") or DEFAULT_INDEX_DIR)


def open_index(name: str, sha256: str) -> CatalogIndex:
    """The index `name` under `index_dir()`, if its catalog.db has the pinned sha256."""
    index = CatalogIndex(index_dir() / name)
    found = _file_sha256(index.path / DB_NAME)
    if found != sha256:
        raise ValueError(f"index {name!r} has sha256 {found}, but the task pins {sha256}")
    return index


def _file_sha256(path: Path) -> str:
    stat = path.stat()
    return _sha256_of(str(path.resolve()), stat.st_size, stat.st_mtime_ns)


@lru_cache(maxsize=8)
def _sha256_of(path: str, size: int, mtime_ns: int) -> str:
    # size and mtime are part of the cache key, so a rebuilt index is hashed again.
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
