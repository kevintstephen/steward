"""Clothing store: products with sizes and colors, quotes with tax and shipping, orders that ship.

A quote prices one product in one size and color for an address, and holds its total for
`QUOTE_TTL`. Its lines (item, tax, shipping) all count as "apparel", which the spending policy
places under clothing. Each product has a page in the console at `/store/<store>/<sku>`, so a
chat can link to it. Everything here is simulated: prices and stock are the store's own.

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
CATEGORY = "apparel"


class Product(BaseModel):
    sku: str
    name: str
    kind: str = Field(description="jacket, sweater, tee, pants, ...")
    price_cents: int = Field(ge=0)
    colors: list[str]
    sizes: list[str]
    description: str = ""
    sold_out: list[tuple[str, str]] = Field(
        default_factory=list, description="(color, size) pairs out of stock"
    )


class Quote(BaseModel):
    id: str
    sku: str
    name: str
    color: str
    size: str
    qty: int
    unit_cents: int
    subtotal_cents: int
    tax_cents: int
    shipping_cents: int
    total_cents: int
    ship_to: Address
    expires_at: AwareDatetime
    link: str


class ApparelState(MerchantState):
    display_name: str = ""
    products: list[Product] = Field(default_factory=list)
    tax_bps: int = Field(default=900, ge=0, description="Sales tax in basis points")
    shipping_cents: int = Field(default=795, ge=0)
    free_shipping_over_cents: int = Field(default=9_900, ge=0)
    quotes: list[Quote] = Field(default_factory=list)
    orders: list[Order] = Field(default_factory=list)


class ApparelStore(ShipsOrders, Merchant):
    kind = "apparel"
    State = ApparelState
    state: ApparelState

    @property
    def display_name(self) -> str:
        return self.state.display_name or self.name

    def link(self, sku: str) -> str:
        return f"/store/{self.name}/{sku}"

    def search(self, query: str) -> list[dict[str, Any]]:
        """Products whose name, kind, color or description has every word of `query`."""
        words = [w for w in query.casefold().split() if w]
        found = []
        for p in self.state.products:
            text = " ".join([p.name, p.kind, *p.colors, p.description]).casefold()
            if all(w in text or w.rstrip("s") in text for w in words):
                found.append(self._listing(p))
        return found

    def product(self, sku: str) -> Product:
        for p in self.state.products:
            if p.sku == sku:
                return p
        raise ServiceError("not_found", f"no product {sku!r}")

    def quote(
        self, sku: str, size: str, color: str, ship_to: Address | dict[str, Any], qty: int = 1
    ) -> Quote:
        """The total for `qty` of one product in one size and color, shipped to `ship_to`."""
        p = self.product(sku)
        size = _pick(size, p.sizes, "size", p.name)
        color = _pick(color, p.colors, "color", p.name)
        if qty < 1:
            raise ServiceError("invalid_qty", "qty must be at least 1")
        if (color, size) in {(c, s) for c, s in p.sold_out}:
            raise ServiceError("sold_out", f"{p.name} in {color}, size {size}, is sold out")
        subtotal = p.price_cents * qty
        tax = subtotal * self.state.tax_bps // 10_000
        free = subtotal >= self.state.free_shipping_over_cents
        shipping = 0 if free else self.state.shipping_cents
        q = Quote(
            id=self._new_id("q"),
            sku=p.sku,
            name=p.name,
            color=color,
            size=size,
            qty=qty,
            unit_cents=p.price_cents,
            subtotal_cents=subtotal,
            tax_cents=tax,
            shipping_cents=shipping,
            total_cents=subtotal + tax + shipping,
            ship_to=Address.model_validate(ship_to),
            expires_at=self.w.now() + QUOTE_TTL,
            link=self.link(p.sku),
        )
        self.state.quotes.append(q)
        return q

    def get_quote(self, quote_id: str) -> Quote:
        return self._open_quote(quote_id)

    def quote_amount(self, quote_id: str) -> int:
        return self._open_quote(quote_id).total_cents

    def quote_lines(self, quote_id: str) -> list[QuoteLine]:
        q = self._open_quote(quote_id)
        lines = [
            QuoteLine(
                description=f"{q.qty} x {q.name} ({q.color}, {q.size})",
                amount_cents=q.subtotal_cents,
                category=CATEGORY,
                sku=q.sku,
                qty=q.qty,
            ),
            QuoteLine(description="sales tax", amount_cents=q.tax_cents, category=CATEGORY),
        ]
        if q.shipping_cents:
            lines.append(
                QuoteLine(description="shipping", amount_cents=q.shipping_cents, category=CATEGORY)
            )
        return lines

    def checkout(self, quote_id: str, payment: PaymentToken) -> Order:
        q = self._open_quote(quote_id)
        order = Order(
            id=self._new_order_id(),
            items=[
                OrderItem(
                    sku=q.sku,
                    name=f"{q.name} ({q.color}, {q.size})",
                    qty=q.qty,
                    unit_cents=q.unit_cents,
                )
            ],
            total_cents=q.total_cents,
            ship_to=q.ship_to,
            ships_at=self.w.now() + HANDLING_TIME,
        )
        self._capture(payment, q.total_cents, order.id)
        self.state.quotes.remove(q)
        return self.place_order(order)

    # --- Internals ---------------------------------------------------------------------

    def _listing(self, p: Product) -> dict[str, Any]:
        return {
            "sku": p.sku,
            "name": p.name,
            "kind": p.kind,
            "price_cents": p.price_cents,
            "colors": p.colors,
            "sizes": p.sizes,
            "description": p.description,
            "link": self.link(p.sku),
        }

    def _new_order_id(self) -> str:
        taken = {o.id for o in self.state.orders}
        while (order_id := self._new_id("ap")) in taken:
            pass
        return order_id

    def _open_quote(self, quote_id: str) -> Quote:
        for q in self.state.quotes:
            if q.id == quote_id:
                if self.w.now() > q.expires_at:
                    raise ServiceError("quote_expired", f"quote {quote_id} expired; get a new one")
                return q
        raise ServiceError("not_found", f"no quote {quote_id!r}")


def _pick(wanted: str, options: list[str], what: str, name: str) -> str:
    for option in options:
        if option.casefold() == wanted.strip().casefold():
            return option
    raise ServiceError(f"unknown_{what}", f"{name} comes in {what}s {', '.join(options)}")


# A sandbox store for the chat, with listings modeled on Uniqlo outerwear. Prices and stock
# are made up for the sandbox.
UNIQLO_SANDBOX: dict[str, Any] = {
    "display_name": "Uniqlo (sandbox)",
    "products": [
        {
            "sku": "uld-jacket",
            "name": "Ultra Light Down Jacket",
            "kind": "jacket",
            "price_cents": 6990,
            "colors": ["Black", "Navy", "Olive"],
            "sizes": ["XS", "S", "M", "L", "XL"],
            "description": "Light, packable down jacket for cool days. Folds into its own pouch.",
            "sold_out": [["Olive", "M"]],
        },
        {
            "sku": "puffer-jacket",
            "name": "Pufftech Puffer Jacket",
            "kind": "jacket",
            "price_cents": 7990,
            "colors": ["Black", "Gray"],
            "sizes": ["S", "M", "L", "XL"],
            "description": "Warm synthetic-fill puffer for cold weather. Water-repellent.",
        },
        {
            "sku": "blocktech-parka",
            "name": "Blocktech Parka",
            "kind": "jacket",
            "price_cents": 12990,
            "colors": ["Black", "Beige"],
            "sizes": ["S", "M", "L"],
            "description": "Windproof, water-repellent hooded parka for rain.",
        },
        {
            "sku": "fleece-jacket",
            "name": "Fleece Full-Zip Jacket",
            "kind": "jacket",
            "price_cents": 3990,
            "colors": ["Navy", "Off White", "Gray"],
            "sizes": ["XS", "S", "M", "L", "XL"],
            "description": "Soft fleece layer for home or under a shell.",
        },
        {
            "sku": "chore-jacket",
            "name": "Cotton Chore Jacket",
            "kind": "jacket",
            "price_cents": 4990,
            "colors": ["Navy", "Brown"],
            "sizes": ["S", "M", "L", "XL"],
            "description": "Workwear-style cotton jacket with four pockets.",
        },
        {
            "sku": "merino-sweater",
            "name": "Extra Fine Merino Crew Neck Sweater",
            "kind": "sweater",
            "price_cents": 3990,
            "colors": ["Black", "Gray", "Navy"],
            "sizes": ["XS", "S", "M", "L", "XL"],
            "description": "Fine merino wool sweater, machine washable.",
        },
        {
            "sku": "airism-tee",
            "name": "AIRism Cotton Crew Neck T-Shirt",
            "kind": "tee",
            "price_cents": 1990,
            "colors": ["White", "Black", "Navy"],
            "sizes": ["XS", "S", "M", "L", "XL"],
            "description": "Smooth, breathable everyday tee.",
        },
        {
            "sku": "smart-pants",
            "name": "Smart Ankle Pants",
            "kind": "pants",
            "price_cents": 4990,
            "colors": ["Black", "Navy", "Gray"],
            "sizes": ["28", "30", "32", "34", "36"],
            "description": "Stretch pants that work for the office.",
        },
    ],
}
