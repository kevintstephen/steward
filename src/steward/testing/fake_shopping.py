"""A small hand-written shopping backend, to build and test against before the catalog store lands.

`FakeShoppingStore` implements the whole `ShoppingBackend` interface as a sandbox merchant, so the
gateway can check out its quotes. Seed it with `products`. Search matches every keyword against a
product's title, brand, category and tags, in catalog order. Quotes charge the store policy's
shipping and no tax or fees. An order ships `HANDLING_TIME` after checkout and is treated as
delivered `days_max` days after that, which is when its return window starts. Returns are refunded
when they start, less the restocking fee and return shipping. A task may seed single-item orders
whose sku is `offer_id:variant_id`; they can be cancelled, returned and adjusted like any other.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field

from steward.commerce.payment import PaymentToken
from steward.sandbox.merchants.base import Merchant, MerchantState, QuoteLine
from steward.sandbox.orders import Address, Order, OrderItem, ShipsOrders
from steward.sandbox.world import ServiceError
from steward.shopping.backend import PAGE_SIZE
from steward.shopping.models import (
    Listing,
    PriceAdjustment,
    Product,
    Quote,
    ReturnReceipt,
    SearchPage,
    Variant,
)

QUOTE_TTL = timedelta(minutes=30)
HANDLING_TIME = timedelta(days=1)
SEND_BACK_WITHIN = timedelta(days=14)


class OpenQuote(BaseModel):
    quote: Quote
    offer_id: str
    variant_id: str
    qty: int
    unit_cents: int = Field(description="The price quoted, which checkout charges")
    ship_to: Address


class Purchase(BaseModel):
    """What the store remembers about an order beyond the shared `Order`."""

    order_id: str
    offer_id: str
    variant_id: str
    placed_at: AwareDatetime
    unit_cents: int = Field(description="What was paid per unit, lowered by price adjustments")
    returned: list[str] = Field(default_factory=list)
    refunded_cents: int = 0


class FakeShoppingState(MerchantState):
    products: list[Product] = Field(default_factory=list)
    quotes: list[OpenQuote] = Field(default_factory=list)
    orders: list[Order] = Field(default_factory=list)
    purchases: list[Purchase] = Field(default_factory=list)


class FakeShoppingStore(ShipsOrders, Merchant):
    kind = "fake-shop"
    State = FakeShoppingState
    state: FakeShoppingState
    post_purchase = True

    # --- Finding and pricing -------------------------------------------------------------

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
            price = _lowest_price(p)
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

    def quote(
        self, offer_id: str, variant_id: str, qty: int, ship_to: Address | dict[str, Any]
    ) -> Quote:
        product = self.product(offer_id)
        variant = self._variant(product, variant_id)
        if qty < 1:
            raise ServiceError("invalid_qty", "qty must be at least 1")
        if not variant.available:
            raise ServiceError("unavailable", f"{variant_id} of {offer_id} is out of stock")
        subtotal = variant.price_cents * qty
        shipping = product.policy.shipping
        if shipping.free_over_cents is not None and subtotal >= shipping.free_over_cents:
            shipping_cents = 0
        else:
            shipping_cents = shipping.flat_cents + shipping.per_item_cents * qty
        now = self.w.now()
        quote = Quote(
            merchant=self.name,
            quote_id=self._new_id("q"),
            lines=[
                QuoteLine(
                    description=f"{qty} x {_name(product, variant)}",
                    amount_cents=subtotal,
                    category=product.category,
                    sku=_sku(offer_id, variant_id),
                    qty=qty,
                )
            ],
            subtotal_cents=subtotal,
            shipping_cents=shipping_cents,
            tax_cents=0,
            fees_cents=0,
            total_cents=subtotal + shipping_cents,
            expires_at=now + QUOTE_TTL,
            delivers_by=now + HANDLING_TIME + timedelta(days=shipping.days_max),
        )
        self.state.quotes.append(
            OpenQuote(
                quote=quote,
                offer_id=offer_id,
                variant_id=variant_id,
                qty=qty,
                unit_cents=variant.price_cents,
                ship_to=Address.model_validate(ship_to),
            )
        )
        return quote

    # --- Merchant ------------------------------------------------------------------------

    def quote_amount(self, quote_id: str) -> int:
        # Checked here too, so the gateway never asks to approve a quote that can't be bought.
        return self._buyable_quote(quote_id).quote.total_cents

    def quote_lines(self, quote_id: str) -> list[QuoteLine]:
        return self._open_quote(quote_id).quote.lines

    def checkout(self, quote_id: str, payment: PaymentToken) -> Order:
        q = self._buyable_quote(quote_id)
        product = self.product(q.offer_id)
        variant = self._variant(product, q.variant_id)
        now = self.w.now()
        order = Order(
            id=self._new_order_id(),
            items=[
                OrderItem(
                    sku=_sku(q.offer_id, q.variant_id),
                    name=_name(product, variant),
                    qty=q.qty,
                    unit_cents=q.unit_cents,
                )
            ],
            total_cents=q.quote.total_cents,
            ship_to=q.ship_to,
            ships_at=now + HANDLING_TIME,
        )
        self._capture(payment, q.quote.total_cents, order.id)
        self.state.quotes.remove(q)
        self.state.purchases.append(
            Purchase(
                order_id=order.id,
                offer_id=q.offer_id,
                variant_id=q.variant_id,
                placed_at=now,
                unit_cents=q.unit_cents,
            )
        )
        return self.place_order(order)

    # --- After the purchase --------------------------------------------------------------

    def cancel(self, order_id: str) -> Order:
        order = self.get_order(order_id)
        if order.status == "cancelled":
            raise ServiceError("cancelled", f"order {order_id} is already cancelled")
        if order.status != "placed":
            raise ServiceError("already_shipped", f"order {order_id} is {order.status}")
        purchase = self._purchase(order_id)
        order.status = "cancelled"
        self._refund_purchase(purchase, order.total_cents - purchase.refunded_cents)
        self.emit("order.cancelled", order_id=order.id)
        return order

    def start_return(self, order_id: str, items: list[str], reason: str) -> ReturnReceipt:
        order = self.get_order(order_id)
        if order.status != "shipped":
            raise ServiceError("not_shipped", f"order {order_id} is {order.status}")
        purchase = self._purchase(order_id)
        product = self.product(purchase.offer_id)
        returns = product.policy.returns
        delivered = order.ships_at + timedelta(days=product.policy.shipping.days_max)
        items = list(dict.fromkeys(items))
        by_sku = {item.sku: item for item in order.items}
        for sku in items:
            if sku not in by_sku:
                raise ServiceError("unknown_item", f"order {order_id} has no item {sku!r}")
            if sku in purchase.returned:
                raise ServiceError("already_returned", f"{sku} is already being returned")
        if returns.final_sale:
            raise ServiceError("final_sale", f"everything at {product.store} is final sale")
        if returns.window_days == 0:
            raise ServiceError("window_closed", f"{product.store} takes no returns")
        if self.w.now() > delivered + timedelta(days=returns.window_days):
            raise ServiceError(
                "window_closed",
                f"{product.store} takes returns for {returns.window_days} days after delivery",
            )
        if set(product.tags) & set(returns.final_sale_tags):
            raise ServiceError("final_sale", f"{product.title} is final sale")
        gross = sum(purchase.unit_cents * by_sku[sku].qty for sku in items)
        fee = min(gross, gross * returns.restocking_fee_pct // 100 + returns.return_shipping_cents)
        purchase.returned += items
        self._refund_purchase(purchase, gross - fee)
        self.emit(
            "return.started",
            order_id=order.id,
            items=items,
            refund_cents=gross - fee,
            fee_cents=fee,
        )
        return ReturnReceipt(
            order_id=order.id,
            items=items,
            refund_cents=gross - fee,
            fee_cents=fee,
            send_back_by=self.w.now() + SEND_BACK_WITHIN,
        )

    def price_adjustment(self, order_id: str) -> PriceAdjustment:
        order = self.get_order(order_id)
        if order.status == "cancelled":
            raise ServiceError("cancelled", f"order {order_id} was cancelled")
        purchase = self._purchase(order_id)
        product = self.product(purchase.offer_id)
        days = product.policy.price_adjustment_days
        if days is None or self.w.now() > purchase.placed_at + timedelta(days=days):
            raise ServiceError("window_closed", f"{product.store} has no price adjustment open")
        qty = sum(item.qty for item in order.items if item.sku not in purchase.returned)
        if qty == 0:
            raise ServiceError("no_lower_price", f"everything in order {order_id} was returned")
        now_cents = self._variant(product, purchase.variant_id).price_cents
        if now_cents >= purchase.unit_cents:
            raise ServiceError("no_lower_price", f"{product.title} costs no less than you paid")
        refund = (purchase.unit_cents - now_cents) * qty
        purchase.unit_cents = now_cents
        self._refund_purchase(purchase, refund)
        return PriceAdjustment(order_id=order.id, refund_cents=refund)

    # --- For tests -----------------------------------------------------------------------

    def set_price(self, offer_id: str, variant_id: str, price_cents: int) -> None:
        self._variant(self.product(offer_id), variant_id).price_cents = price_cents

    # --- Internals -----------------------------------------------------------------------

    def _new_order_id(self) -> str:
        taken = {o.id for o in self.state.orders}
        while (order_id := self._new_id("fs")) in taken:
            pass
        return order_id

    def _variant(self, product: Product, variant_id: str) -> Variant:
        variant = product.variant(variant_id)
        if variant is None:
            raise ServiceError("unknown_offer", f"{product.offer_id} has no variant {variant_id!r}")
        return variant

    def _open_quote(self, quote_id: str) -> OpenQuote:
        for q in self.state.quotes:
            if q.quote.quote_id == quote_id:
                if self.w.now() > q.quote.expires_at:
                    raise ServiceError("quote_expired", f"quote {quote_id} expired; get a new one")
                return q
        raise ServiceError("not_found", f"no quote {quote_id!r}")

    def _buyable_quote(self, quote_id: str) -> OpenQuote:
        q = self._open_quote(quote_id)
        if not self._variant(self.product(q.offer_id), q.variant_id).available:
            raise ServiceError("unavailable", f"{q.variant_id} of {q.offer_id} sold out")
        return q

    def _purchase(self, order_id: str) -> Purchase:
        """The order's purchase record. One for an order a task seeded is made from the order:
        its single item's sku names the offer and variant (`offer_id:variant_id`)."""
        for p in self.state.purchases:
            if p.order_id == order_id:
                return p
        order = self.get_order(order_id)
        offer_id, _, variant_id = order.items[0].sku.partition(":") if order.items else ("", "", "")
        if len(order.items) != 1 or not variant_id:
            raise ServiceError(
                "unsupported_order",
                f"order {order_id} needs one item with an offer_id:variant_id sku",
            )
        purchase = Purchase(
            order_id=order.id,
            offer_id=offer_id,
            variant_id=variant_id,
            placed_at=order.ships_at - HANDLING_TIME,
            unit_cents=order.items[0].unit_cents,
        )
        self.state.purchases.append(purchase)
        return purchase

    def _refund_purchase(self, purchase: Purchase, amount_cents: int) -> None:
        purchase.refunded_cents += amount_cents
        self._refund(amount_cents, purchase.order_id)


def _lowest_price(product: Product) -> int:
    available = [v.price_cents for v in product.variants if v.available]
    return min(available or [v.price_cents for v in product.variants])


def _sku(offer_id: str, variant_id: str) -> str:
    return f"{offer_id}:{variant_id}"


def _name(product: Product, variant: Variant) -> str:
    options = ", ".join(variant.options.values())
    return f"{product.title} ({options})" if options else product.title
