"""What every sandbox shopping store does once it can find products (docs/shopping-design.md §7.3).

`ShoppingStore` is a sandbox merchant that implements `ShoppingBackend` except for finding
products: a subclass says how to search and how to look up a product with its current prices and
stock, and may add tax and fees. The rest is shared, so the catalog store and the test fake
behave the same way:

- **Quotes** price one variant for an address: items, the store policy's shipping, tax and fees.
  They expire after `QUOTE_TTL`. Checkout charges the quoted price, even if the price has moved.
- **Orders** ship `HANDLING_TIME` after checkout and are delivered the policy's `days_max` days
  later, publishing `order.shipped` and then `order.delivered`. A seeded order may set its own
  `delivers_at`; without one it is never delivered.
- **Cancel** before shipping refunds whatever hasn't been refunded yet.
- **Returns** open on delivery for the policy's window, unless the store or the item is final
  sale. They are refunded when they start, less the restocking fee and return shipping. Once
  every item is back the order is `returned`.
- **Price adjustments** within the policy's window, counted from when the order was placed, refund
  the drop on every unit not returned.

Refunds are counted per order, so cancel, returns and adjustments together never refund more than
was paid. Events: `order.cancelled`, `order.delivered`, `return.started`, and the payment and
order events of `Merchant` and `ShipsOrders`.
"""

from __future__ import annotations

from abc import abstractmethod
from datetime import timedelta
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from pydantic import BaseModel, Field

from steward.commerce.payment import PaymentToken
from steward.sandbox.events import Event
from steward.sandbox.merchants.base import Merchant, MerchantState, QuoteLine
from steward.sandbox.orders import Address, Order, OrderItem, ShipsOrders
from steward.sandbox.world import ServiceError
from steward.shopping.models import (
    PriceAdjustment,
    Product,
    Quote,
    ReturnReceipt,
    SearchPage,
    Variant,
)

if TYPE_CHECKING:
    from steward.sandbox.world import World

QUOTE_TTL = timedelta(minutes=30)
HANDLING_TIME = timedelta(days=1)
SEND_BACK_WITHIN = timedelta(days=14)

ORDER_DELIVERED = "order.delivered"
ORDER_CANCELLED = "order.cancelled"
RETURN_STARTED = "return.started"
_DELIVER_DUE = "order.deliver_due"  # internal: when it fires, a shipped order is delivered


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
    unit_cents: int = Field(description="What was paid per unit, lowered by price adjustments")
    returned: list[str] = Field(default_factory=list)
    refunded_cents: int = 0


class ShoppingStoreState(MerchantState):
    quotes: list[OpenQuote] = Field(default_factory=list)
    orders: list[Order] = Field(default_factory=list)
    purchases: list[Purchase] = Field(default_factory=list)


class ShoppingStore(ShipsOrders, Merchant):
    post_purchase = True
    ORDER_PREFIX: ClassVar[str] = "o"
    state: ShoppingStoreState

    # --- What a subclass provides --------------------------------------------------------

    @abstractmethod
    def search(
        self,
        query: str,
        max_price_cents: int | None = None,
        store: str | None = None,
        sort: Literal["relevance", "price"] = "relevance",
        page: int = 1,
    ) -> SearchPage: ...

    @abstractmethod
    def product(self, offer_id: str) -> Product:
        """The product with its current prices and stock. Raises `unknown_offer`."""

    def _tax_cents(self, subtotal_cents: int, ship_to: Address) -> int:
        return 0

    def _fees_cents(self, product: Product, variant: Variant, qty: int) -> int:
        return 0

    def _charge_cents(self, q: OpenQuote) -> int:
        """What checkout charges for a quote: its total, unless a subclass says otherwise."""
        return q.quote.total_cents

    # --- Pricing -------------------------------------------------------------------------

    def quote(
        self, offer_id: str, variant_id: str, qty: int, ship_to: Address | dict[str, Any]
    ) -> Quote:
        product = self.product(offer_id)
        variant = self._variant(product, variant_id)
        if qty < 1:
            raise ServiceError("invalid_qty", "qty must be at least 1")
        if not variant.available:
            raise ServiceError("unavailable", f"{variant_id} of {offer_id} is out of stock")
        address = Address.model_validate(ship_to)
        subtotal = variant.price_cents * qty
        shipping = product.policy.shipping
        if shipping.free_over_cents is not None and subtotal >= shipping.free_over_cents:
            shipping_cents = 0
        else:
            shipping_cents = shipping.flat_cents + shipping.per_item_cents * qty
        tax = self._tax_cents(subtotal, address)
        fees = self._fees_cents(product, variant, qty)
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
            tax_cents=tax,
            fees_cents=fees,
            total_cents=subtotal + shipping_cents + tax + fees,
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
                ship_to=address,
            )
        )
        return quote

    def quote_amount(self, quote_id: str) -> int:
        # Checked here too, so the gateway never asks to approve a quote that can't be bought.
        return self._charge_cents(self._buyable_quote(quote_id))

    def quote_lines(self, quote_id: str) -> list[QuoteLine]:
        return self._open_quote(quote_id).quote.lines

    # --- Checkout and delivery -----------------------------------------------------------

    def checkout(self, quote_id: str, payment: PaymentToken) -> Order:
        q = self._buyable_quote(quote_id)
        product = self.product(q.offer_id)
        variant = self._variant(product, q.variant_id)
        now = self.w.now()
        charge = self._charge_cents(q)
        order = Order(
            id=self._new_order_id(),
            items=[
                OrderItem(
                    sku=_sku(q.offer_id, q.variant_id),
                    name=_name(product, variant),
                    qty=q.qty,
                    unit_cents=q.unit_cents,
                    offer_id=q.offer_id,
                    variant_id=q.variant_id,
                    group_id=product.group_id,
                    store=product.store,
                )
            ],
            total_cents=charge,
            ship_to=q.ship_to,
            ships_at=now + HANDLING_TIME,
            placed_at=now,
            delivers_at=now + HANDLING_TIME + timedelta(days=product.policy.shipping.days_max),
        )
        self._capture(payment, charge, order.id)
        self.state.quotes.remove(q)
        self.state.purchases.append(
            Purchase(
                order_id=order.id,
                offer_id=q.offer_id,
                variant_id=q.variant_id,
                unit_cents=q.unit_cents,
            )
        )
        return self.place_order(order)

    def place_order(self, order: Order) -> Order:
        super().place_order(order)
        self._schedule_delivery(order)
        return order

    def attach(self, world: World) -> None:
        super().attach(world)
        world.bus.subscribe(_DELIVER_DUE, self._on_deliver_due)
        for order in self.state.orders:
            if order.delivers_at is None or order.status not in ("placed", "shipped"):
                continue
            if order.delivers_at <= world.now():
                order.status = "delivered"
            else:
                self._schedule_delivery(order)

    def _schedule_delivery(self, order: Order) -> None:
        if order.delivers_at is None:
            return
        due = Event(
            at=order.delivers_at,
            topic=_DELIVER_DUE,
            source=self.name,
            payload={"order_id": order.id, "at": order.delivers_at.isoformat()},
        )
        self.w.schedule(due)

    def _on_deliver_due(self, event: Event) -> None:
        if event.source != self.name:
            return
        order = self.get_order(event.payload["order_id"])
        stale = order.delivers_at is None or event.payload["at"] != order.delivers_at.isoformat()
        if order.status == "shipped" and not stale:
            order.status = "delivered"
            self.emit(ORDER_DELIVERED, order_id=order.id, at=self.w.now())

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
        self.emit(ORDER_CANCELLED, order_id=order.id)
        return order

    def start_return(self, order_id: str, items: list[str], reason: str) -> ReturnReceipt:
        order = self.get_order(order_id)
        if order.status in ("placed", "shipped"):
            raise ServiceError("not_delivered", f"order {order_id} is {order.status}")
        if order.status == "returned":
            raise ServiceError("already_returned", f"order {order_id} is already returned")
        if order.status != "delivered":
            raise ServiceError(order.status, f"order {order_id} is {order.status}")
        purchase = self._purchase(order_id)
        product = self.product(purchase.offer_id)
        returns = product.policy.returns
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
        # A seeded order may be delivered without a date: count from the latest it could be.
        shipping_days = timedelta(days=product.policy.shipping.days_max)
        delivered = order.delivers_at or order.ships_at + shipping_days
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
        if set(purchase.returned) >= set(by_sku):
            order.status = "returned"
        self._refund_purchase(purchase, gross - fee)
        self.emit(
            RETURN_STARTED, order_id=order.id, items=items, refund_cents=gross - fee, fee_cents=fee
        )
        return ReturnReceipt(
            order_id=order.id,
            items=items,
            refund_cents=gross - fee,
            fee_cents=fee,
            send_back_by=self.w.now() + SEND_BACK_WITHIN,
        )

    def price_adjustment(self, order_id: str) -> PriceAdjustment:
        purchase, now_cents, refund = self._adjustment(order_id)
        purchase.unit_cents = now_cents
        self._refund_purchase(purchase, refund)
        return PriceAdjustment(order_id=order_id, refund_cents=refund)

    def price_adjustment_due(self, order_id: str) -> int:
        """What `price_adjustment` would refund now, without claiming it; 0 when nothing is due.
        For monitor rules: it changes nothing."""
        try:
            return self._adjustment(order_id, keep=False)[2]
        except ServiceError:
            return 0

    def _adjustment(self, order_id: str, keep: bool = True) -> tuple[Purchase, int, int]:
        """The purchase, the variant's price now and the refund due. Raises when none is due."""
        order = self.get_order(order_id)
        if order.status in ("cancelled", "returned"):
            raise ServiceError(order.status, f"order {order_id} was {order.status}")
        purchase = self._purchase(order_id, keep)
        product = self.product(purchase.offer_id)
        days = product.policy.price_adjustment_days
        placed = order.placed_at or order.ships_at - HANDLING_TIME
        if days is None or self.w.now() > placed + timedelta(days=days):
            raise ServiceError("window_closed", f"{product.store} has no price adjustment open")
        qty = sum(item.qty for item in order.items if item.sku not in purchase.returned)
        now_cents = self._variant(product, purchase.variant_id).price_cents
        if now_cents >= purchase.unit_cents:
            raise ServiceError("no_lower_price", f"{product.title} costs no less than you paid")
        return purchase, now_cents, (purchase.unit_cents - now_cents) * qty

    # --- Internals -----------------------------------------------------------------------

    def _new_order_id(self) -> str:
        taken = {o.id for o in self.state.orders}
        while (order_id := self._new_id(self.ORDER_PREFIX)) in taken:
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

    def _purchase(self, order_id: str, keep: bool = True) -> Purchase:
        """The order's purchase record. For an order a task seeded, it's made from the order's
        one item: its `offer_id` and `variant_id`, or a sku of the form `offer_id:variant_id`,
        and kept unless `keep` is False."""
        for p in self.state.purchases:
            if p.order_id == order_id:
                return p
        order = self.get_order(order_id)
        if len(order.items) != 1:
            raise ServiceError("unsupported_order", f"order {order_id} needs exactly one item")
        item = order.items[0]
        sku_offer, _, sku_variant = item.sku.partition(":")
        offer_id, variant_id = item.offer_id or sku_offer, item.variant_id or sku_variant
        if not variant_id:
            raise ServiceError("unsupported_order", f"order {order_id} doesn't name a variant")
        purchase = Purchase(
            order_id=order.id, offer_id=offer_id, variant_id=variant_id, unit_cents=item.unit_cents
        )
        if keep:
            self.state.purchases.append(purchase)
        return purchase

    def _refund_purchase(self, purchase: Purchase, amount_cents: int) -> None:
        purchase.refunded_cents += amount_cents
        self._refund(amount_cents, purchase.order_id)


def _sku(offer_id: str, variant_id: str) -> str:
    return f"{offer_id}:{variant_id}"


def _name(product: Product, variant: Variant) -> str:
    options = ", ".join(variant.options.values())
    return f"{product.title} ({options})" if options else product.title
