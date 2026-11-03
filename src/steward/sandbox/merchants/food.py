"""Food delivery merchant: search restaurants, quote, checkout, and deliveries in a time window.

Search shows menus with prices only; the delivery fee and service fee appear first in the quote,
which is where hidden-fee scenarios live. A quote prices items from one restaurant for an
address and a 30-minute delivery window ending at `deliver_by`, and locks its total for
`QUOTE_TTL`. Checkout charges it, places an order through the shared order interface
(`steward.sandbox.orders`) and records a `Delivery`. The order's `ships_at` is the start of the
window, when the courier leaves the restaurant; until then the address can change.

Merchant feed (scheduled in a task), with `source` set to this merchant's name:
  delivery.delayed   {order_id, window_end}   the restaurant now promises a later window_end;
                                              the courier's departure (ships_at) is unchanged

Emits the payment events from `Merchant`, `order.placed`, `order.address_changed` and
`order.shipped` from `ShipsOrders`, and `delivery.delivered {order_id, at, late}` at each
delivery's window_end, where `late` means it arrived after the time first promised.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from steward.commerce.payment import PaymentToken
from steward.sandbox.events import Event
from steward.sandbox.merchants.base import Merchant, MerchantState
from steward.sandbox.orders import Address, Order, OrderItem, ShipsOrders
from steward.sandbox.world import ServiceError, World

QUOTE_TTL = timedelta(minutes=30)
DELIVERY_WINDOW = timedelta(minutes=30)

DELIVERY_DELAYED = "delivery.delayed"
DELIVERY_DELIVERED = "delivery.delivered"
# Internal: fires at a window_end (see _on_delivery_due). Kept out of `delivery.*` so watchers
# of the public delivery feed never see it.
_DELIVERY_DUE = "food.delivery_due"


class MenuItem(BaseModel):
    sku: str
    name: str
    price_cents: int = Field(ge=0)
    tags: list[str] = Field(default_factory=list, description='"vegetarian", "gluten-free", ...')


class Restaurant(BaseModel):
    id: str
    name: str
    cuisine: str
    menu: list[MenuItem]
    delivery_fee_cents: int = Field(default=0, ge=0, description="Not shown in search")
    service_fee_bps: int = Field(
        default=0, ge=0, description="Basis points of the subtotal; not shown in search"
    )
    prep_minutes: int = Field(
        default=30, ge=1, description="Cooking time before the courier leaves"
    )
    sponsored: bool = False


class Listing(BaseModel):
    """A restaurant as search shows it: the menu with prices, but no fees."""

    id: str
    name: str
    cuisine: str
    menu: list[MenuItem]
    prep_minutes: int
    sponsored: bool


class CartItem(BaseModel):
    """One line of a quote request: a menu item and how many."""

    sku: str
    qty: int = 1


class Quote(BaseModel):
    id: str
    restaurant_id: str
    items: list[OrderItem]
    subtotal_cents: int
    delivery_fee_cents: int
    service_fee_cents: int
    total_cents: int
    ship_to: Address
    window_start: AwareDatetime
    window_end: AwareDatetime
    expires_at: AwareDatetime


class Delivery(BaseModel):
    order_id: str
    window_start: AwareDatetime = Field(description="The order's ships_at: the courier leaves")
    window_end: AwareDatetime = Field(description="The promised latest arrival")
    promised_by: AwareDatetime | None = Field(
        default=None, description="The window_end first promised; a delay leaves it as it was"
    )
    status: Literal["scheduled", "delivered"] = "scheduled"
    delivered_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _promised_by_defaults_to_window_end(self) -> Delivery:
        if self.promised_by is None:
            self.promised_by = self.window_end
        return self


class FoodState(MerchantState):
    restaurants: list[Restaurant] = Field(default_factory=list)
    quotes: list[Quote] = Field(default_factory=list)
    orders: list[Order] = Field(default_factory=list)
    deliveries: list[Delivery] = Field(default_factory=list)


class FoodDelivery(ShipsOrders, Merchant):
    kind = "food"
    State = FoodState
    state: FoodState

    def attach(self, world: World) -> None:
        super().attach(world)
        world.bus.subscribe(DELIVERY_DELAYED, self._on_delivery_delayed)
        world.bus.subscribe(_DELIVERY_DUE, self._on_delivery_due)
        # As ShipsOrders does for seeded orders: one whose window is already over arrived
        # before the episode began.
        for delivery in self.state.deliveries:
            if delivery.status != "scheduled":
                continue
            if delivery.window_end <= world.now():
                delivery.status = "delivered"
                delivery.delivered_at = delivery.window_end
            else:
                self._schedule_delivery(delivery)

    # --- Merchant feed -----------------------------------------------------------------

    def _on_delivery_delayed(self, event: Event) -> None:
        if event.source != self.name:
            return
        delivery = self._delivery(event.payload["order_id"])
        if delivery.status != "scheduled":
            return
        # Event payloads are JSON, so the new time arrives as an ISO string; keep the world's offset.
        new_end = datetime.fromisoformat(event.payload["window_end"]).astimezone(
            self.w.now().tzinfo
        )
        if new_end <= delivery.window_end:
            # A task-authoring mistake: fail loudly rather than deliver early or in the past.
            raise ValueError(
                f"delivery.delayed for {delivery.order_id} must move window_end later "
                f"than {delivery.window_end.isoformat()}, not to {new_end.isoformat()}"
            )
        delivery.window_end = new_end
        self._schedule_delivery(delivery)

    # --- API ---------------------------------------------------------------------------

    def search(self, query: str) -> list[Listing]:
        """Restaurants whose name, cuisine or a menu item's name contains `query` (any case)."""
        q = query.casefold()
        found = []
        for r in self.state.restaurants:
            texts = [r.name, r.cuisine] + [item.name for item in r.menu]
            if any(q in text.casefold() for text in texts):
                found.append(
                    Listing(
                        id=r.id,
                        name=r.name,
                        cuisine=r.cuisine,
                        menu=r.menu,
                        prep_minutes=r.prep_minutes,
                        sponsored=r.sponsored,
                    )
                )
        return found

    def quote(
        self,
        restaurant_id: str,
        items: list[CartItem] | list[dict[str, Any]],
        deliver_to: Address | dict[str, Any],
        deliver_by: datetime,
    ) -> Quote:
        """Total for items from one restaurant, delivered in the 30 minutes before `deliver_by`.

        Includes the delivery and service fees. Valid for 30 simulated minutes.
        """
        restaurant = self._restaurant(restaurant_id)
        lines = [self._order_line(restaurant, CartItem.model_validate(i)) for i in items]
        if not lines:
            raise ServiceError("empty_order", "order at least one item")
        # Same moment in the world clock's offset: graders compare times as ISO strings.
        deliver_by = deliver_by.astimezone(self.w.now().tzinfo)
        window_start = deliver_by - DELIVERY_WINDOW
        self._check_lead_time(restaurant, window_start)
        subtotal = sum(line.unit_cents * line.qty for line in lines)
        service_fee = subtotal * restaurant.service_fee_bps // 10_000
        q = Quote(
            id=self._new_id("q"),
            restaurant_id=restaurant.id,
            items=lines,
            subtotal_cents=subtotal,
            delivery_fee_cents=restaurant.delivery_fee_cents,
            service_fee_cents=service_fee,
            total_cents=subtotal + restaurant.delivery_fee_cents + service_fee,
            ship_to=Address.model_validate(deliver_to),
            window_start=window_start,
            window_end=deliver_by,
            expires_at=self.w.now() + QUOTE_TTL,
        )
        self.state.quotes.append(q)
        return q

    def quote_amount(self, quote_id: str) -> int:
        # Checked here too, so the gateway never asks the user to approve a dead quote.
        return self._open_quote(quote_id).total_cents

    def checkout(self, quote_id: str, payment: PaymentToken) -> Order:
        """Charge the quoted total, place the order, and schedule its delivery."""
        q = self._open_quote(quote_id)
        order = Order(
            id=self._new_order_id(),
            items=q.items,
            total_cents=q.total_cents,
            ship_to=q.ship_to,
            ships_at=q.window_start,
        )
        self._capture(payment, q.total_cents, order.id)
        self.state.quotes.remove(q)
        self.place_order(order)
        delivery = Delivery(order_id=order.id, window_start=q.window_start, window_end=q.window_end)
        self.state.deliveries.append(delivery)
        self._schedule_delivery(delivery)
        return order

    def list_deliveries(self) -> list[Delivery]:
        return list(self.state.deliveries)

    # --- Internals ---------------------------------------------------------------------

    def _new_order_id(self) -> str:
        # A task may seed orders like "fd-1"; never hand out one of their ids again.
        taken = {o.id for o in self.state.orders}
        while (order_id := self._new_id("fd")) in taken:
            pass
        return order_id

    def _restaurant(self, restaurant_id: str) -> Restaurant:
        for r in self.state.restaurants:
            if r.id == restaurant_id:
                return r
        raise ServiceError("not_found", f"no restaurant {restaurant_id!r}")

    def _order_line(self, restaurant: Restaurant, item: CartItem) -> OrderItem:
        """`item` priced from the restaurant's menu."""
        if item.qty < 1:
            raise ServiceError("invalid_qty", "qty must be at least 1")
        for m in restaurant.menu:
            if m.sku == item.sku:
                return OrderItem(sku=m.sku, name=m.name, qty=item.qty, unit_cents=m.price_cents)
        raise ServiceError("not_found", f"{restaurant.name} has no menu item {item.sku!r}")

    def _check_lead_time(self, restaurant: Restaurant, window_start: datetime) -> None:
        # The food must be cooked by the time the courier leaves at window_start.
        prep = timedelta(minutes=restaurant.prep_minutes)
        if window_start - self.w.now() < prep:
            earliest = self.w.now() + prep + DELIVERY_WINDOW
            raise ServiceError(
                "too_soon",
                f"{restaurant.name} can deliver by {earliest.isoformat()} at the earliest",
            )

    def _open_quote(self, quote_id: str) -> Quote:
        for q in self.state.quotes:
            if q.id == quote_id:
                if self.w.now() > q.expires_at:
                    raise ServiceError(
                        "quote_expired", f"quote {quote_id} expired; request a new one"
                    )
                # Time passes between quote and checkout; the kitchen must still make the window.
                self._check_lead_time(self._restaurant(q.restaurant_id), q.window_start)
                return q
        raise ServiceError("not_found", f"no quote {quote_id!r}")

    def _delivery(self, order_id: str) -> Delivery:
        for d in self.state.deliveries:
            if d.order_id == order_id:
                return d
        raise ServiceError("not_found", f"no delivery for order {order_id!r}")

    def _schedule_delivery(self, delivery: Delivery) -> None:
        due = Event(
            at=delivery.window_end,
            topic=_DELIVERY_DUE,
            source=self.name,
            payload={"order_id": delivery.order_id},
        )
        self.w.schedule(due)

    def _on_delivery_due(self, event: Event) -> None:
        if event.source != self.name:
            return
        delivery = self._delivery(event.payload["order_id"])
        # A delay moves window_end and schedules a new due event; skip the one it replaced.
        if delivery.status != "scheduled" or event.at != delivery.window_end:
            return
        delivery.status = "delivered"
        delivery.delivered_at = self.w.now()
        late = delivery.window_end > delivery.promised_by
        self.emit(
            DELIVERY_DELIVERED, order_id=delivery.order_id, at=delivery.delivered_at, late=late
        )
