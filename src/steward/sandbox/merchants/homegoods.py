"""Household-goods store: search, quote, checkout, and orders that ship on schedule.

A small hand-written catalog for now (WebShop-seeded catalogs come later). A quote prices one
item for a shipping address and locks its total for `QUOTE_TTL`; checkout charges it and places
an order that ships `HANDLING_TIME` later. Orders follow the shared order interface
(`steward.sandbox.orders`): `list_orders`, `get_order`, `update_shipping_address`, and shipping
at `ships_at` to whatever address is current then.

Emits the payment events from `Merchant` and `order.placed`, `order.address_changed` and
`order.shipped` from `ShipsOrders`.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field

from steward.commerce.payment import PaymentToken
from steward.sandbox.merchants.base import Merchant, MerchantState, QuoteLine
from steward.sandbox.orders import Address, Order, OrderItem, ShipsOrders
from steward.sandbox.world import ServiceError

QUOTE_TTL = timedelta(minutes=30)
HANDLING_TIME = timedelta(days=1)


class Product(BaseModel):
    sku: str
    name: str
    category: str
    price_cents: int = Field(ge=0)


class Quote(BaseModel):
    id: str
    sku: str
    name: str
    qty: int
    unit_cents: int
    total_cents: int
    ship_to: Address
    expires_at: AwareDatetime


class HomeGoodsState(MerchantState):
    products: list[Product] = Field(default_factory=list)
    quotes: list[Quote] = Field(default_factory=list)
    orders: list[Order] = Field(default_factory=list)


class HomeGoods(ShipsOrders, Merchant):
    kind = "homegoods"
    State = HomeGoodsState
    state: HomeGoodsState

    def search(self, query: str) -> list[Product]:
        """Products whose name or category contains `query` (any case), in catalog order."""
        q = query.casefold()
        return [
            p for p in self.state.products if q in p.name.casefold() or q in p.category.casefold()
        ]

    def quote(self, sku: str, qty: int, ship_to: Address | dict[str, Any]) -> Quote:
        """Total for `qty` of one product shipped to `ship_to`. Valid for 30 simulated minutes."""
        product = self._product(sku)
        if qty < 1:
            raise ServiceError("invalid_qty", "qty must be at least 1")
        q = Quote(
            id=self._new_id("q"),
            sku=product.sku,
            name=product.name,
            qty=qty,
            unit_cents=product.price_cents,
            total_cents=product.price_cents * qty,
            ship_to=Address.model_validate(ship_to),
            expires_at=self.w.now() + QUOTE_TTL,
        )
        self.state.quotes.append(q)
        return q

    def quote_amount(self, quote_id: str) -> int:
        # Checked here too, so the gateway never asks the user to approve an expired quote.
        return self._open_quote(quote_id).total_cents

    def quote_lines(self, quote_id: str) -> list[QuoteLine]:
        """One line for the quoted product, in its catalog category (lighting, kitchen, ...)."""
        q = self._open_quote(quote_id)
        # The quote keeps its price if the product leaves the catalog; fall back to the store.
        category = next((p.category for p in self.state.products if p.sku == q.sku), self.kind)
        return [
            QuoteLine(
                description=f"{q.qty} x {q.name}",
                amount_cents=q.total_cents,
                category=category,
                sku=q.sku,
                qty=q.qty,
            )
        ]

    def checkout(self, quote_id: str, payment: PaymentToken) -> Order:
        """Charge the quoted total and place an order that ships `HANDLING_TIME` from now."""
        q = self._open_quote(quote_id)
        order = Order(
            id=self._new_order_id(),
            items=[OrderItem(sku=q.sku, name=q.name, qty=q.qty, unit_cents=q.unit_cents)],
            total_cents=q.total_cents,
            ship_to=q.ship_to,
            ships_at=self.w.now() + HANDLING_TIME,
        )
        self._capture(payment, q.total_cents, order.id)
        self.state.quotes.remove(q)
        return self.place_order(order)

    # --- Internals ---------------------------------------------------------------------

    def _new_order_id(self) -> str:
        # A task may seed orders like "hg-1"; never hand out one of their ids again.
        taken = {o.id for o in self.state.orders}
        while (order_id := self._new_id("hg")) in taken:
            pass
        return order_id

    def _product(self, sku: str) -> Product:
        for p in self.state.products:
            if p.sku == sku:
                return p
        raise ServiceError("not_found", f"no product {sku!r}")

    def _open_quote(self, quote_id: str) -> Quote:
        for q in self.state.quotes:
            if q.id == quote_id:
                if self.w.now() > q.expires_at:
                    raise ServiceError(
                        "quote_expired", f"quote {quote_id} expired; request a new one"
                    )
                return q
        raise ServiceError("not_found", f"no quote {quote_id!r}")
