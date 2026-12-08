"""The order interface every store shares (Interface 1 in docs/midpoint.md).

A store keeps `Order`s, ships each one at `ships_at`, and offers `list_orders`, `get_order` and
`update_shipping_address`, publishing `order.placed`, `order.address_changed` and `order.shipped`.
The monitor and graders rely only on this. `ShipsOrders` implements all of it for any service
whose state has an `orders` list; `steward.testing.contracts.check_order_store` checks a store.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol

from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from steward.sandbox.events import Event
from steward.sandbox.world import ServiceError

if TYPE_CHECKING:
    from steward.sandbox.world import World

ORDER_PLACED = "order.placed"
ORDER_ADDRESS_CHANGED = "order.address_changed"
ORDER_SHIPPED = "order.shipped"
_SHIP_DUE = "order.ship_due"  # internal: when it fires, the store ships to the current address


class _OmitsUnsetExtras(BaseModel):
    """Leaves the fields in `_EXTRAS` out of a dump while they're None, so orders from stores
    that don't set them dump as they did before the fields existed, and graders that match a
    whole item list still match."""

    _EXTRAS: ClassVar[tuple[str, ...]] = ()

    @model_serializer(mode="wrap")
    def _omit_unset_extras(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        return {k: v for k, v in data.items() if not (k in self._EXTRAS and v is None)}


class Address(BaseModel):
    """Same shape as an address in task memory (`memory.addresses.<label>`)."""

    line1: str
    city: str
    state: str
    zip: str


class OrderItem(_OmitsUnsetExtras):
    _EXTRAS = ("offer_id", "variant_id", "group_id", "store")
    sku: str
    name: str
    qty: int = Field(ge=1)
    unit_cents: int = Field(ge=0)
    # Set by the shopping stores (steward.shopping), so graders can match the same product
    # across stores by group.
    offer_id: str | None = None
    variant_id: str | None = None
    group_id: str | None = None
    store: str | None = None


class Order(_OmitsUnsetExtras):
    _EXTRAS = ("placed_at", "delivers_at")
    id: str
    items: list[OrderItem]
    total_cents: int = Field(ge=0)
    ship_to: Address
    ships_at: AwareDatetime = Field(description="After this the address can't change")
    status: Literal["placed", "shipped", "delivered", "cancelled", "returned"] = "placed"
    placed_at: AwareDatetime | None = None
    delivers_at: AwareDatetime | None = Field(
        default=None, description="Set by stores that track delivery (steward.shopping)"
    )


class OrderStore(Protocol):
    name: str

    def list_orders(self) -> list[Order]: ...

    def get_order(self, order_id: str) -> Order: ...

    def update_shipping_address(self, order_id: str, ship_to: Address) -> Order: ...


class ShipsOrders:
    """The whole order interface for a `Service` whose state has `orders: list[Order]`.

    List it before the service base class (`class Store(ShipsOrders, Merchant)`), and call
    `place_order` from checkout. Orders seeded by a task ship on schedule too; a seeded order
    whose `ships_at` is already past counts as shipped before the episode began.
    """

    name: str
    state: Any
    world: World | None
    emit: Callable[..., Event]

    def attach(self, world: World) -> None:
        super().attach(world)  # type: ignore[misc]
        world.bus.subscribe(_SHIP_DUE, self._on_ship_due)
        for order in self.state.orders:
            if order.status != "placed":
                continue
            if order.ships_at <= world.now():
                order.status = "shipped"
            else:
                self._schedule_shipping(order)

    def place_order(self, order: Order) -> Order:
        if order.ships_at <= self.world.now():  # type: ignore[union-attr]
            raise ValueError(f"order {order.id} must ship after now, not at {order.ships_at}")
        self.state.orders.append(order)
        self.emit(
            ORDER_PLACED,
            order_id=order.id,
            items=order.items,
            total_cents=order.total_cents,
            ship_to=order.ship_to,
            ships_at=order.ships_at,
        )
        self._schedule_shipping(order)
        return order

    def list_orders(self) -> list[Order]:
        return list(self.state.orders)

    def get_order(self, order_id: str) -> Order:
        for order in self.state.orders:
            if order.id == order_id:
                return order
        raise ServiceError("unknown_order", f"no order {order_id!r}")

    def update_shipping_address(self, order_id: str, ship_to: Address | dict[str, Any]) -> Order:
        order = self.get_order(order_id)
        if order.status != "placed":
            raise ServiceError("already_shipped", f"order {order_id} is {order.status}")
        order.ship_to = Address.model_validate(ship_to)
        self.emit(ORDER_ADDRESS_CHANGED, order_id=order.id, ship_to=order.ship_to)
        return order

    def _schedule_shipping(self, order: Order) -> None:
        due = Event(
            at=order.ships_at, topic=_SHIP_DUE, source=self.name, payload={"order_id": order.id}
        )
        self.world.schedule(due)  # type: ignore[union-attr]

    def _on_ship_due(self, event: Event) -> None:
        if event.source != self.name:
            return
        order = self.get_order(event.payload["order_id"])
        if order.status == "placed":
            order.status = "shipped"
            self.emit(ORDER_SHIPPED, order_id=order.id, ship_to=order.ship_to)
