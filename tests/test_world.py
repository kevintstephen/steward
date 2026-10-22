from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel

from steward.sandbox import Event, Service, World

T0 = datetime(2026, 11, 2, 9, tzinfo=UTC)


class InventoryState(BaseModel):
    stock: dict[str, int] = {}


class Inventory(Service):
    """Toy service: decrements stock when a sale event fires."""

    name = "inventory"
    State = InventoryState

    def attach(self, world: World) -> None:
        super().attach(world)
        world.bus.subscribe("sale.*", self._on_sale)

    def _on_sale(self, event: Event) -> None:
        item = event.payload["item"]
        self.state.stock[item] -= 1
        if self.state.stock[item] == 0:
            self.world.emit("inventory.sold_out", self.name, item=item)


def world() -> World:
    w = World(T0)
    w.register(Inventory({"stock": {"lamp": 2}}))
    return w


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def test_naive_start_time_rejected():
    with pytest.raises(ValueError):
        World(datetime(2026, 11, 2))


def test_scheduled_events_fire_in_time_order_and_move_clock():
    w = world()
    seen = []
    w.bus.subscribe("*", lambda e: seen.append((e.topic, w.now())))
    w.schedule(Event(at=at(5), topic="b"))
    w.schedule(Event(at=at(1), topic="a"))
    w.schedule(Event(at=at(30), topic="c"))
    fired = w.advance(timedelta(days=1))
    assert [e.topic for e in fired] == ["a", "b"]
    assert seen == [("a", at(1)), ("b", at(5))]
    assert w.now() == at(24)


def test_same_time_events_keep_schedule_order():
    w = world()
    for topic in ["x", "y", "z"]:
        w.schedule(Event(at=at(1), topic=topic))
    assert [e.topic for e in w.advance(timedelta(hours=1))] == ["x", "y", "z"]


def test_handlers_mutate_state_and_emit_follow_up_events():
    w = world()
    w.schedule(Event(at=at(1), topic="sale.made", payload={"item": "lamp"}))
    w.schedule(Event(at=at(2), topic="sale.made", payload={"item": "lamp"}))
    w.advance(timedelta(hours=3))
    assert w.services["inventory"].state.stock["lamp"] == 0
    assert [e.topic for e in w.bus.log] == ["sale.made", "sale.made", "inventory.sold_out"]
    assert w.bus.log[-1].at == at(2)


def test_cannot_go_backwards():
    w = world()
    w.advance(timedelta(hours=2))
    with pytest.raises(ValueError):
        w.advance_to(at(1))
    with pytest.raises(ValueError):
        w.schedule(Event(at=at(1), topic="late"))


def test_snapshot_restore_round_trip():
    w = world()
    w.schedule(Event(at=at(1), topic="sale.made", payload={"item": "lamp"}))
    w.schedule(Event(at=at(10), topic="sale.made", payload={"item": "lamp"}))
    w.advance(timedelta(hours=2))
    snap = w.snapshot()

    w.advance(timedelta(days=1))
    assert w.services["inventory"].state.stock["lamp"] == 0

    w.restore(snap)
    assert w.now() == at(2)
    assert w.services["inventory"].state.stock["lamp"] == 1
    assert [e.topic for e in w.snapshot().pending] == ["sale.made"]
    # Replaying from the snapshot reaches the same end state.
    w.advance(timedelta(days=1))
    assert w.services["inventory"].state.stock["lamp"] == 0


def test_snapshot_is_json_serializable():
    w = world()
    w.emit("note", "test", when=at(3).date())
    snap = w.snapshot()
    assert snap.log[0].payload == {"when": "2026-11-02"}
    assert type(snap).model_validate_json(snap.model_dump_json()) == snap
