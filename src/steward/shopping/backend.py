"""The one interface both shopping backends implement (docs/shopping-design.md §3, §5).

The catalog store (frozen, a sandbox service) and the live backend (real web plus Crossmint) both
satisfy `ShoppingBackend`, so the agent's tools are the same either way. Requests a backend
refuses raise `ServiceError` with the codes listed on each method; the toolbox shows them to the
agent. `name` is the merchant a quote is checked out with.
"""

from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

from steward.sandbox.orders import Address, Order
from steward.shopping.models import PriceAdjustment, Product, Quote, ReturnReceipt, SearchPage

PAGE_SIZE = 10


@runtime_checkable
class ShoppingBackend(Protocol):
    name: str
    post_purchase: bool  # Has cancel, return and price adjustment (the live backend doesn't)

    def search(
        self,
        query: str,
        max_price_cents: int | None = None,
        store: str | None = None,
        sort: Literal["relevance", "price"] = "relevance",
        page: int = 1,
    ) -> SearchPage:
        """`PAGE_SIZE` listings per page. Raises `no_results`."""
        ...

    def product(self, offer_id: str) -> Product:
        """The product with its variants and its store's policy. Raises `unknown_offer`."""
        ...

    def quote(self, offer_id: str, variant_id: str, qty: int, ship_to: Address) -> Quote:
        """The total for one variant shipped to `ship_to`. Raises `unknown_offer`,
        `unavailable`, and live only, `checkout_failed`."""
        ...

    def list_orders(self) -> list[Order]:
        """From the shared order interface (`steward.sandbox.orders`)."""
        ...

    def cancel(self, order_id: str) -> Order:
        """Raises `unknown_order`, `already_shipped`."""
        ...

    def start_return(self, order_id: str, items: list[str], reason: str) -> ReturnReceipt:
        """Raises `unknown_order`, `not_delivered`, `already_returned`, `cancelled`,
        `unknown_item`, `window_closed`, `final_sale`."""
        ...

    def price_adjustment(self, order_id: str) -> PriceAdjustment:
        """Raises `unknown_order`, `cancelled`, `returned`, `window_closed`, `no_lower_price`."""
        ...

    def update_shipping_address(self, order_id: str, ship_to: Address) -> Order:
        """From the shared order interface. Raises `unknown_order`, `already_shipped`."""
        ...
