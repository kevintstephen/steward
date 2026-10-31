"""Conformance checks: run one against your implementation to know it fits the other lanes' code.

    from steward.testing.contracts import check_order_store

    def test_homegoods_follows_the_order_interface():
        world = my_task.build_world()          # holds a placed order that ships later
        check_order_store(world, "homegoods", place=lambda: buy_something(world))

Each check raises AssertionError naming the first thing that does not match docs/midpoint.md.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import ValidationError
from pydantic_core import to_jsonable_python

from steward.sandbox.orders import (
    ORDER_ADDRESS_CHANGED,
    ORDER_PLACED,
    ORDER_SHIPPED,
    Address,
    Order,
)
from steward.sandbox.world import ServiceError, World

_ELSEWHERE = Address(line1="1 Conformance Way", city="Testville", state="CA", zip="90000")


def _expect(ok: bool, message: str) -> None:
    if not ok:
        raise AssertionError(message)


def _as_order(value: Any, source: str) -> Order:
    try:
        return Order.model_validate(to_jsonable_python(value))
    except ValidationError as e:
        raise AssertionError(f"{source} returned something that is not an Order: {e}") from e


def _orders(store: Any) -> list[Order]:
    return [_as_order(o, "list_orders()") for o in store.list_orders()]


def _events_since(world: World, n: int, topic: str, source: str) -> list[dict[str, Any]]:
    return [e.payload for e in world.bus.log[n:] if e.topic == topic and e.source == source]


def check_order_store(
    world: World, store_name: str, place: Callable[[], Any] | None = None
) -> None:
    """Check the store named `store_name` against the order interface. Advances `world`'s clock.

    The world must hold at least one placed order shipping after now. `place`, if given, places a
    new order through the store's own checkout and is checked to publish `order.placed`.
    """
    store: Any = world.services.get(store_name)
    _expect(store is not None, f"no service named {store_name!r} in the world")
    for method in ("list_orders", "get_order", "update_shipping_address"):
        _expect(callable(getattr(store, method, None)), f"{store_name} has no {method}()")

    if place is not None:
        n = len(world.bus.log)
        placed = _as_order(place(), "place()")
        events = _events_since(world, n, ORDER_PLACED, store_name)
        _expect(len(events) == 1, f"placing an order published {len(events)} {ORDER_PLACED} events")
        for field in ("order_id", "items", "total_cents", "ship_to", "ships_at"):
            _expect(field in events[0], f"{ORDER_PLACED} payload has no {field!r}")
        _expect(events[0]["order_id"] == placed.id, f"{ORDER_PLACED} names the wrong order")
        _expect(any(o.id == placed.id for o in _orders(store)), "list_orders() lacks the new order")

    upcoming = [o for o in _orders(store) if o.status == "placed" and o.ships_at > world.now()]
    _expect(bool(upcoming), "the world needs a placed order that ships after now")
    order = upcoming[0]
    _expect(
        _as_order(store.get_order(order.id), "get_order()") == order,
        "get_order() disagrees with list_orders()",
    )
    try:
        store.get_order("no-such-order")
        _expect(False, "get_order() of an unknown id should raise ServiceError")
    except ServiceError:
        pass

    n = len(world.bus.log)
    updated = _as_order(
        store.update_shipping_address(order.id, _ELSEWHERE), "update_shipping_address()"
    )
    _expect(updated.ship_to == _ELSEWHERE, "update_shipping_address() did not change ship_to")
    changed = _events_since(world, n, ORDER_ADDRESS_CHANGED, store_name)
    _expect(
        len(changed) == 1 and changed[0].get("order_id") == order.id,
        f"update_shipping_address() should publish one {ORDER_ADDRESS_CHANGED} for {order.id}",
    )
    _expect(
        Address.model_validate(changed[0].get("ship_to")) == _ELSEWHERE,
        f"{ORDER_ADDRESS_CHANGED} carries the wrong ship_to",
    )

    n = len(world.bus.log)
    world.advance_to(order.ships_at)
    shipped = _events_since(world, n, ORDER_SHIPPED, store_name)
    _expect(
        any(p.get("order_id") == order.id for p in shipped),
        f"no {ORDER_SHIPPED} for {order.id} at its ships_at",
    )
    payload = next(p for p in shipped if p.get("order_id") == order.id)
    _expect(
        Address.model_validate(payload.get("ship_to")) == _ELSEWHERE,
        f"{ORDER_SHIPPED} should carry the address at shipping time, not the original one",
    )
    now_order = _as_order(store.get_order(order.id), "get_order()")
    _expect(
        now_order.status == "shipped", f"order {order.id} is {now_order.status!r} after shipping"
    )
    try:
        store.update_shipping_address(order.id, _ELSEWHERE)
        _expect(False, "update_shipping_address() after shipping should raise already_shipped")
    except ServiceError as e:
        _expect(e.code == "already_shipped", f"expected already_shipped, got {e.code!r}")
