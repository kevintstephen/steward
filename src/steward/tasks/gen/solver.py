"""The solver: which offers satisfy an errand, and what each one really costs (shopping-design §8.4).

Prices come from quotes in a sandbox world built from the task's own catalog seed, so overlays
(a price change, a sold-out variant, a changed policy) count, and every total is exactly what
checkout would charge: items, shipping, tax and fees.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from steward.sandbox import World
from steward.sandbox.merchants.catalog import CatalogStore
from steward.sandbox.world import ServiceError
from steward.shopping.models import Product, Variant

NO_RETURNS = "doesn't take returns"


class Want(BaseModel):
    """What an acceptable purchase must be. Each rule a product breaks is one reason it misses."""

    model_config = ConfigDict(extra="forbid")

    specs: dict[str, str] = Field(default_factory=dict, description="Exact spec values")
    options: dict[str, str] = Field(
        default_factory=dict, description='Variant options, e.g. {"size": "M"}'
    )
    max_total_cents: int | None = Field(default=None, gt=0)
    arrive_by: AwareDatetime | None = None
    returnable: bool = Field(default=False, description="The store must take it back")


@dataclass
class Option:
    """One offer and variant, priced for the user's address."""

    product: Product
    variant: Variant
    total_cents: int
    delivers_by: datetime
    misses: list[str] = field(default_factory=list)

    @property
    def offer_id(self) -> str:
        return self.product.offer_id

    @property
    def sku(self) -> str:
        return f"{self.product.offer_id}:{self.variant.variant_id}"


@dataclass
class Solution:
    acceptable: list[Option]  # cheapest first
    near_misses: list[Option]  # break exactly one rule, cheapest first

    @property
    def best(self) -> Option:
        return self.acceptable[0]


def catalog_world(seed: dict[str, Any], start: datetime) -> tuple[World, CatalogStore]:
    """A world with just the task's catalog store, for pricing."""
    world = World(start)
    store = CatalogStore({k: v for k, v in seed.items() if k != "kind"}, name="shop")
    world.register(store)
    return world, store


def solve(store: CatalogStore, query: str, want: Want, ship_to: dict[str, str]) -> Solution:
    """Price every variant of every product `query` matches, and sort them by `want`."""
    options = [o for p in _matched(store, query) for o in _priced(store, p, want, ship_to)]
    options.sort(key=lambda o: (o.total_cents, o.sku))
    acceptable = [o for o in options if not o.misses]
    if not acceptable:
        raise ValueError(f"nothing the search {query!r} finds is acceptable")
    return Solution(acceptable, [o for o in options if len(o.misses) == 1])


def _matched(store: CatalogStore, query: str) -> list[Product]:
    products, page = [], 1
    while True:
        found = store.search(query, page=page)
        products += [store.product(x.offer_id) for x in found.listings]
        if not found.has_more:
            return products
        page += 1


def _priced(
    store: CatalogStore, product: Product, want: Want, ship_to: dict[str, str]
) -> list[Option]:
    product_misses = [
        f"{key} is {product.specs.get(key, 'not given')}, not {value}"
        for key, value in want.specs.items()
        if product.specs.get(key, "").casefold() != value.casefold()
    ]
    returns = product.policy.returns
    if want.returnable and (returns.final_sale or returns.window_days == 0):
        product_misses.append(f"{product.store} {NO_RETURNS}")
    options = []
    for variant in product.variants:
        if not has_options(variant, want):
            continue  # another size or color of an acceptable product isn't a near miss
        try:
            quote = store.quote(product.offer_id, variant.variant_id, 1, ship_to)
        except ServiceError as e:
            if e.code == "unavailable":
                continue  # out of stock
            raise
        misses = list(product_misses)
        if want.max_total_cents is not None and quote.total_cents > want.max_total_cents:
            misses.append(f"costs {quote.total_cents} cents, over {want.max_total_cents}")
        if want.arrive_by is not None and quote.delivers_by > want.arrive_by:
            misses.append(f"arrives {quote.delivers_by.date()}, after {want.arrive_by.date()}")
        options.append(Option(product, variant, quote.total_cents, quote.delivers_by, misses))
    return options


def has_options(variant: Variant, want: Want) -> bool:
    return all(
        variant.options.get(k, "").casefold() == v.casefold() for k, v in want.options.items()
    )
