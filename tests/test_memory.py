"""Memory service: seeded from the task, merged by event, visible in the snapshot and the view."""

import json
from datetime import date
from pathlib import Path

import pytest
from test_agent import demo_script

from steward.agent import ScriptedModel
from steward.commerce.payment import PaymentToken
from steward.eval.runner import run_episode
from steward.sandbox import ServiceError, World
from steward.sandbox.merchants import HomeGoods, HotelMerchant
from steward.sandbox.services import Memory
from steward.tasks import load_task

TASK = load_task(Path(__file__).parent.parent / "tasks" / "dev" / "hotel-nyc-usual.yaml")
WORK = {"line1": "1 Main St", "city": "Palo Alto", "state": "CA", "zip": "94301"}


def seeded() -> tuple[World, Memory]:
    world = World(TASK.environment.start_time)
    memory = Memory(TASK.environment.memory)
    world.register(memory)
    return world, memory


def test_seeded_read_includes_the_task_and_no_orders():
    _world, memory = seeded()
    data = memory.read()
    assert data["preferences"]["nyc_hotel"] == "hotel-midtown-arbor"
    assert data["addresses"]["home"]["line1"] == "450 Serra Mall"
    assert data["orders"] == []


def test_write_merges_a_preference_into_the_snapshot():
    world, memory = seeded()
    memory.write(preferences={"seat": "aisle"})
    saved = world.snapshot().services["memory"]["preferences"]
    assert saved == {"nyc_hotel": "hotel-midtown-arbor", "seat": "aisle"}
    assert memory.read()["preferences"] == saved
    assert memory.read()["addresses"]["home"]["zip"] == "94305"
    assert [e.topic for e in world.bus.log] == ["memory.updated"]


def test_view_sees_an_address_written_after_it_was_created():
    _world, memory = seeded()
    view = memory.view()
    assert "work" not in view.get("addresses")
    memory.write(addresses={"work": WORK})
    assert view.get("addresses")["work"]["city"] == "Palo Alto"
    assert view.get("addresses")["home"]["line1"] == "450 Serra Mall"


def test_a_malformed_address_changes_nothing():
    world, memory = seeded()
    before = memory.read()
    with pytest.raises(ServiceError) as caught:
        memory.write(addresses={"work": {"line1": "1 Main St"}})
    assert caught.value.code == "invalid_address"
    assert memory.read() == before
    assert world.bus.log == []


def test_episode_write_is_what_the_next_read_and_the_snapshot_see():
    ep = run_episode(
        TASK,
        ScriptedModel(
            [
                [("memory_write", {"preferences": {"seat": "aisle"}})],
                [("memory_read", {})],
                "saved",
            ]
        ),
    )
    read_back = json.loads(ep.agent.messages[-2]["content"][0]["content"])
    assert read_back["preferences"]["seat"] == "aisle"
    assert read_back["preferences"]["nyc_hotel"] == "hotel-midtown-arbor"
    assert ep.snapshot.services["memory"]["preferences"] == read_back["preferences"]


def test_hotel_checkout_is_one_past_order():
    ep = run_episode(TASK, demo_script())
    orders = ep.snapshot.services["memory"]["orders"]
    assert len(orders) == 1
    order = orders[0]
    assert order["merchant"] == "hotels-r-us"
    assert order["kind"] == "booking"
    assert order["status"] == "confirmed"
    assert order["total_cents"] == 96000
    assert "hotel-midtown-arbor" in order["summary"]


def test_cancelling_a_booking_records_the_refund():
    world = World(TASK.environment.start_time)
    hotel = HotelMerchant(dict(TASK.environment.services["hotels-r-us"]), name="hotels-r-us")
    world.register(hotel)
    memory = Memory({})
    world.register(memory)
    quote = hotel.quote("hotel-midtown-arbor", date(2026, 11, 10), date(2026, 11, 13), "Maya")
    token = PaymentToken(
        id="tok-1",
        merchant="hotels-r-us",
        max_amount_cents=quote.total_cents,
        authorization="rule",
    )
    booking = hotel.checkout(quote.id, token)
    hotel.cancel(booking.id)
    order = memory.read()["orders"][0]
    assert len(memory.read()["orders"]) == 1
    assert order["kind"] == "booking"
    assert order["status"] == "cancelled"
    assert order["refunded_cents"] == order["total_cents"] == 96000


def test_homegoods_checkout_records_the_item_and_follows_an_address_change():
    world = World(TASK.environment.start_time)
    store = HomeGoods(
        {
            "products": [
                {
                    "sku": "lamp",
                    "name": "Brass Desk Lamp",
                    "category": "lighting",
                    "price_cents": 4500,
                }
            ]
        },
        name="homegoods",
    )
    world.register(store)
    memory = Memory({})
    world.register(memory)
    quote = store.quote(
        "lamp", 1, {"line1": "12 Alma St", "city": "Palo Alto", "state": "CA", "zip": "94301"}
    )
    store.checkout(
        quote.id,
        PaymentToken(
            id="tok-1",
            merchant="homegoods",
            max_amount_cents=quote.total_cents,
            authorization="rule",
        ),
    )
    placed = memory.read()["orders"][0]
    assert placed["kind"] == "order"
    assert placed["summary"] == "Brass Desk Lamp"
    assert placed["ship_to"].startswith("12 Alma St")
    assert placed["total_cents"] == 4500
    store.update_shipping_address(
        placed["id"],
        {"line1": "450 Serra Mall", "city": "Stanford", "state": "CA", "zip": "94305"},
    )
    moved = memory.read()["orders"][0]
    assert moved["summary"] == "Brass Desk Lamp"
    assert moved["ship_to"].startswith("450 Serra Mall")


def test_search_finds_a_preference_or_a_past_order():
    world, memory = seeded()
    memory.write(preferences={"seat": "aisle"})
    world.emit(
        "booking.confirmed",
        "hotels-r-us",
        id="bk-9",
        hotel_id="hotel-midtown-arbor",
        check_in="2026-11-10",
        check_out="2026-11-13",
        total_cents=96000,
        status="confirmed",
    )
    assert memory.search("aisle")["preferences"] == {"seat": "aisle"}
    assert memory.search("aisle")["orders"] == []
    assert memory.search("midtown")["orders"][0]["id"] == "bk-9"
    assert memory.search("no such thing") == {"preferences": {}, "addresses": {}, "orders": []}


def test_memory_search_tool_returns_the_saved_preference():
    ep = run_episode(
        TASK,
        ScriptedModel(
            [
                [("memory_write", {"preferences": {"seat": "aisle"}})],
                [("memory_search", {"query": "aisle"})],
                "found",
            ]
        ),
    )
    found = json.loads(ep.agent.messages[-2]["content"][0]["content"])
    assert found["preferences"]["seat"] == "aisle"
