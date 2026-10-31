from datetime import UTC, datetime, timedelta

import pytest

from steward.sandbox.orders import Address, Order, OrderItem
from steward.sandbox.world import Service, World
from steward.testing.contracts import check_order_store
from steward.testing.fakes import FakeOrderStore, FakeOrderStoreState

START = datetime(2026, 11, 2, 17, tzinfo=UTC)
HOME = Address(line1="450 Serra Mall", city="Stanford", state="CA", zip="94305")


def order(order_id="o-1", hours=30):
    return Order(
        id=order_id,
        items=[OrderItem(sku="mug", name="Mug", qty=1, unit_cents=1500)],
        total_cents=1500,
        ship_to=HOME,
        ships_at=START + timedelta(hours=hours),
    )


def world_with(store_cls, orders):
    world = World(START)
    world.register(store_cls({"orders": [o.model_dump() for o in orders]}, name="shop"))
    return world


def test_reference_store_conforms_including_checkout():
    world = world_with(FakeOrderStore, [order()])
    store = world.services["shop"]
    check_order_store(world, "shop", place=lambda: store.place_order(order("o-2", hours=40)))


def test_a_corrected_address_is_the_one_that_ships():
    world = world_with(FakeOrderStore, [order()])
    elsewhere = {"line1": "1 Other Rd", "city": "Menlo Park", "state": "CA", "zip": "94025"}
    world.services["shop"].update_shipping_address("o-1", elsewhere)
    world.advance(timedelta(days=2))
    shipped = [e for e in world.bus.log if e.topic == "order.shipped"]
    assert [e.payload["ship_to"]["line1"] for e in shipped] == ["1 Other Rd"]


class SilentUpdates(FakeOrderStore):
    def update_shipping_address(self, order_id, ship_to):
        order = self.get_order(order_id)
        order.ship_to = Address.model_validate(ship_to)
        return order


class NeverShips(FakeOrderStore):
    def _on_ship_due(self, event):
        pass


class NoOrders(Service):
    kind = "nothing"
    State = FakeOrderStoreState


@pytest.mark.parametrize(
    "store_cls, orders, message",
    [
        (SilentUpdates, [order()], "should publish one order.address_changed"),
        (NeverShips, [order()], "no order.shipped for o-1"),
        (FakeOrderStore, [], "needs a placed order that ships after now"),
        (NoOrders, [], "shop has no list_orders()"),
    ],
)
def test_broken_stores_fail_with_a_clear_message(store_cls, orders, message):
    with pytest.raises(AssertionError, match=message):
        check_order_store(world_with(store_cls, orders), "shop")


def test_a_seeded_order_already_due_counts_as_shipped():
    world = world_with(FakeOrderStore, [order(hours=-1)])
    assert world.services["shop"].get_order("o-1").status == "shipped"


def test_placing_an_order_that_ships_in_the_past_is_rejected():
    world = world_with(FakeOrderStore, [])
    with pytest.raises(ValueError, match="must ship after now"):
        world.services["shop"].place_order(order(hours=0))
