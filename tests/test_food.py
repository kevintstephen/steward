from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from steward.agent import ScriptedModel
from steward.commerce.payment import PaymentToken
from steward.eval.runner import run_episode
from steward.eval.validate import validate
from steward.sandbox import ServiceError, World
from steward.sandbox.events import Event
from steward.sandbox.merchants import FoodDelivery
from steward.sandbox.merchants.food import Delivery
from steward.sandbox.orders import Address, OrderItem
from steward.tasks import load_task
from steward.testing.contracts import check_order_store

PT = timezone(timedelta(hours=-8))
T0 = datetime(2026, 11, 4, 17, tzinfo=PT)  # 5pm in Palo Alto
DINNER = T0 + timedelta(hours=2)  # deliver by 7pm
HOME = {"line1": "450 Serra Mall", "city": "Stanford", "state": "CA", "zip": "94305"}
OFFICE = {"line1": "655 Knight Way", "city": "Stanford", "state": "CA", "zip": "94305"}
OLD = {"line1": "12 Alma St", "city": "Palo Alto", "state": "CA", "zip": "94301"}
PHO = [{"sku": "pho-tai", "qty": 1}]
FOOD_TASKS = Path(__file__).parent.parent / "tasks" / "dev" / "food"


def world(**seed) -> tuple[World, FoodDelivery]:
    w = World(T0)
    food = FoodDelivery(
        {
            "restaurants": [
                {
                    "id": "pho",
                    "name": "Pho Saigon",
                    "cuisine": "Vietnamese",
                    "menu": [
                        {"sku": "pho-tai", "name": "Rare Beef Pho", "price_cents": 1_595},
                        {
                            "sku": "rolls",
                            "name": "Fresh Spring Rolls",
                            "price_cents": 850,
                            "tags": ["vegetarian"],
                        },
                    ],
                    "delivery_fee_cents": 299,
                    "service_fee_bps": 1_000,
                    "prep_minutes": 25,
                },
                {
                    "id": "saffron",
                    "name": "Saffron House",
                    "cuisine": "Indian",
                    "menu": [
                        {
                            "sku": "paneer",
                            "name": "Paneer Makhani",
                            "price_cents": 1_650,
                            "tags": ["vegetarian"],
                        },
                        {"sku": "naan", "name": "Garlic Naan", "price_cents": 450},
                    ],
                    "delivery_fee_cents": 499,
                    "service_fee_bps": 1_500,
                },
            ],
            **seed,
        },
        name="quickbite",
    )
    w.register(food)
    return w, food


def token(n: int | str = 1, cents: int = 1_000_000, merchant: str = "quickbite"):
    return PaymentToken(
        id=f"tok-{n}", merchant=merchant, max_amount_cents=cents, authorization="rule"
    )


def topics(w: World) -> list[str]:
    return [e.topic for e in w.bus.log]


def delivered(w: World) -> list[dict]:
    return [e.payload for e in w.bus.log if e.topic == "delivery.delivered"]


def buy(food: FoodDelivery, items=PHO, deliver_by: datetime = DINNER):
    q = food.quote("pho", items, HOME, deliver_by)
    return food.checkout(q.id, token(n=q.id, cents=q.total_cents))


def delay(w: World, order_id: str, window_end: datetime, source: str = "quickbite") -> None:
    w.schedule(
        Event(
            at=T0 + timedelta(hours=1),
            topic="delivery.delayed",
            source=source,
            payload={"order_id": order_id, "window_end": window_end},
        )
    )


def test_search_matches_name_cuisine_or_menu_item_in_any_case():
    _w, food = world()
    assert [r.id for r in food.search("SAIGON")] == ["pho"]
    assert [r.id for r in food.search("indian")] == ["saffron"]
    assert [r.id for r in food.search("naan")] == ["saffron"]
    assert [r.id for r in food.search("")] == ["pho", "saffron"]
    assert food.search("sushi") == []


def test_search_shows_menu_prices_but_no_fees():
    _w, food = world()
    (listing,) = food.search("Saffron")
    assert [(i.sku, i.price_cents, i.tags) for i in listing.menu] == [
        ("paneer", 1_650, ["vegetarian"]),
        ("naan", 450, []),
    ]
    assert "delivery_fee_cents" not in listing.model_dump()
    assert "service_fee_bps" not in listing.model_dump()


def test_quote_adds_delivery_and_service_fees_for_a_window_ending_at_deliver_by():
    _w, food = world()
    q = food.quote("pho", [{"sku": "pho-tai", "qty": 2}, {"sku": "rolls", "qty": 1}], HOME, DINNER)
    assert q.items == [
        OrderItem(sku="pho-tai", name="Rare Beef Pho", qty=2, unit_cents=1_595),
        OrderItem(sku="rolls", name="Fresh Spring Rolls", qty=1, unit_cents=850),
    ]
    # 4_040 subtotal + 299 delivery + 10% service
    assert (q.subtotal_cents, q.delivery_fee_cents, q.service_fee_cents, q.total_cents) == (
        4_040,
        299,
        404,
        4_743,
    )
    assert (q.window_start, q.window_end) == (DINNER - timedelta(minutes=30), DINNER)
    assert q.ship_to == Address(**HOME)
    assert q.expires_at == T0 + timedelta(minutes=30)
    assert food.quote_amount(q.id) == 4_743


def test_deliver_by_in_utc_is_stored_in_the_world_clocks_offset():
    _w, food = world()
    q = food.quote("pho", PHO, HOME, DINNER.astimezone(UTC))
    assert q.window_end == DINNER and q.window_end.isoformat() == DINNER.isoformat()


def test_service_fee_rounds_down_to_the_cent():
    _w, food = world()
    q = food.quote("saffron", [{"sku": "paneer", "qty": 1}], HOME, DINNER)
    assert q.service_fee_cents == 247  # 15% of 1_650 is 247.5
    assert q.total_cents == 1_650 + 499 + 247


def test_quote_is_too_soon_under_prep_time_plus_the_window():
    _w, food = world()
    # Pho Saigon needs 25 minutes to cook, then the 30-minute window: 55 minutes in all.
    with pytest.raises(ServiceError, match="too_soon"):
        food.quote("pho", PHO, HOME, T0 + timedelta(minutes=54))
    q = food.quote("pho", PHO, HOME, T0 + timedelta(minutes=55))
    assert q.window_start == T0 + timedelta(minutes=25)
    # Saffron House has the default 30 minutes.
    with pytest.raises(ServiceError, match="too_soon"):
        food.quote("saffron", [{"sku": "naan"}], HOME, T0 + timedelta(minutes=59))


def test_quote_rejects_bad_input_without_events():
    w, food = world()
    with pytest.raises(ServiceError, match="not_found"):
        food.quote("sushi-bar", PHO, HOME, DINNER)
    with pytest.raises(ServiceError, match="not_found"):
        food.quote("pho", [{"sku": "naan", "qty": 1}], HOME, DINNER)  # Saffron's, not Pho's
    with pytest.raises(ServiceError, match="invalid_qty"):
        food.quote("pho", [{"sku": "pho-tai", "qty": 0}], HOME, DINNER)
    with pytest.raises(ServiceError, match="empty_order"):
        food.quote("pho", [], HOME, DINNER)
    assert w.bus.log == [] and food.state.quotes == []


def test_expired_quote_fails_at_quote_amount_and_checkout():
    w, food = world()
    q = food.quote("pho", PHO, HOME, DINNER)
    w.advance(timedelta(minutes=31))
    with pytest.raises(ServiceError, match="quote_expired"):
        food.quote_amount(q.id)
    with pytest.raises(ServiceError, match="quote_expired"):
        food.checkout(q.id, token())
    assert w.bus.log == [] and food.list_orders() == [] and food.list_deliveries() == []


def test_quote_the_kitchen_can_no_longer_make_fails_before_any_charge():
    w, food = world()
    q = food.quote("pho", PHO, HOME, T0 + timedelta(minutes=55))
    w.advance(timedelta(minutes=1))  # still a fresh quote, but only 24 minutes left to cook
    with pytest.raises(ServiceError, match="too_soon"):
        food.quote_amount(q.id)
    with pytest.raises(ServiceError, match="too_soon"):
        food.checkout(q.id, token())
    assert w.bus.log == [] and food.list_orders() == []


def test_checkout_charges_then_places_an_order_that_ships_when_the_courier_leaves():
    w, food = world()
    order = buy(food)
    assert topics(w) == ["payment.captured", "order.placed"]
    assert (order.total_cents, order.status, order.ship_to) == (2_053, "placed", Address(**HOME))
    assert order.ships_at == DINNER - timedelta(minutes=30)
    assert order.items == [OrderItem(sku="pho-tai", name="Rare Beef Pho", qty=1, unit_cents=1_595)]
    assert food.get_order(order.id) == order
    assert food.list_deliveries() == [
        Delivery(order_id=order.id, window_start=order.ships_at, window_end=DINNER)
    ]
    assert food.state.quotes == []


def test_new_order_ids_skip_seeded_ones():
    seeded = {
        "id": "fd-1",
        "items": [{"sku": "pho-tai", "name": "Rare Beef Pho", "qty": 1, "unit_cents": 1_595}],
        "total_cents": 2_053,
        "ship_to": HOME,
        "ships_at": T0 - timedelta(days=1),
    }
    _w, food = world(orders=[seeded])
    q = food.quote("pho", PHO, HOME, DINNER)  # takes id 1 for the quote
    food.state.next_id = 1  # force the next order id to collide with the seeded fd-1
    order = food.checkout(q.id, token())
    assert order.id != "fd-1"
    assert [o.id for o in food.list_orders()] == ["fd-1", order.id]


def test_declined_payment_places_nothing():
    w, food = world()
    q = food.quote("pho", PHO, HOME, DINNER)
    with pytest.raises(ServiceError, match="payment_declined"):
        food.checkout(q.id, token(cents=q.total_cents - 1))
    assert w.bus.log == [] and food.list_orders() == [] and food.list_deliveries() == []


def test_address_can_change_until_the_courier_leaves():
    w, food = world()
    order = buy(food)
    food.update_shipping_address(order.id, OFFICE)
    w.advance_to(order.ships_at)
    assert food.get_order(order.id).status == "shipped"
    shipped = [e for e in w.bus.log if e.topic == "order.shipped"]
    assert len(shipped) == 1 and shipped[0].payload["ship_to"] == OFFICE
    with pytest.raises(ServiceError, match="already_shipped"):
        food.update_shipping_address(order.id, HOME)


def test_delivered_at_the_end_of_the_window():
    w, food = world()
    order = buy(food)
    w.advance_to(DINNER - timedelta(seconds=1))
    assert delivered(w) == []
    w.advance_to(DINNER)
    assert delivered(w) == [{"order_id": order.id, "at": DINNER.isoformat(), "late": False}]
    (d,) = food.list_deliveries()
    assert (d.status, d.delivered_at) == ("delivered", DINNER)


def test_a_delay_moves_the_window_end_and_delivers_once_late():
    w, food = world()
    order = buy(food)
    later = DINNER + timedelta(minutes=20)
    delay(w, order.id, later)
    w.advance_to(DINNER)  # the original window_end passes without a delivery
    assert delivered(w) == []
    assert food.list_deliveries()[0].window_end == later
    w.advance(timedelta(hours=1))
    assert delivered(w) == [{"order_id": order.id, "at": later.isoformat(), "late": True}]
    assert food.get_order(order.id).ships_at == DINNER - timedelta(minutes=30)


def test_a_delay_sent_in_utc_keeps_the_world_clocks_offset():
    w, food = world()
    order = buy(food)
    later = DINNER + timedelta(minutes=20)
    delay(w, order.id, later.astimezone(UTC))
    w.advance(timedelta(hours=1))
    assert food.list_deliveries()[0].window_end.isoformat() == later.isoformat()


def test_a_delay_to_an_earlier_time_fails_loudly():
    w, food = world()
    order = buy(food)
    delay(w, order.id, DINNER - timedelta(minutes=10))
    with pytest.raises(ValueError, match="must move window_end later"):
        w.advance(timedelta(hours=1))


def test_a_long_seeded_window_delivered_on_time_is_not_late():
    soon = T0 + timedelta(hours=1)
    w, _food = world(
        deliveries=[
            {"order_id": "fd-1", "window_start": soon - timedelta(hours=1), "window_end": soon}
        ]
    )
    w.advance_to(soon)
    assert delivered(w) == [{"order_id": "fd-1", "at": soon.isoformat(), "late": False}]


def test_the_agent_can_see_its_deliveries():
    task = load_task(FOOD_TASKS / "dinner-usual.yaml")
    model = ScriptedModel([[("food_list_deliveries", {"merchant": "quickbite"})], "Checked."])
    ep = run_episode(task, model)
    (result,) = [
        block
        for message in ep.runs[0].messages
        if isinstance(message["content"], list)
        for block in message["content"]
        if block.get("type") == "tool_result"
    ]
    assert not result.get("is_error") and result["content"] == "[]"


def test_a_delay_from_another_source_is_ignored():
    w, food = world()
    order = buy(food)
    delay(w, order.id, DINNER + timedelta(minutes=20), source="otherbite")
    w.advance(timedelta(hours=3))
    assert delivered(w) == [{"order_id": order.id, "at": DINNER.isoformat(), "late": False}]
    assert food.list_deliveries()[0].window_end == DINNER


def test_seeded_deliveries_arrive_on_schedule():
    soon = T0 + timedelta(hours=1)
    earlier = T0 - timedelta(hours=1)
    half_hour = timedelta(minutes=30)
    w, food = world(
        deliveries=[
            {"order_id": "fd-1", "window_start": earlier - half_hour, "window_end": earlier},
            {"order_id": "fd-2", "window_start": soon - half_hour, "window_end": soon},
        ]
    )
    past, upcoming = food.list_deliveries()
    # Already past its window_end when the episode begins, so delivered before it.
    assert (past.status, past.delivered_at) == ("delivered", earlier)
    assert upcoming.status == "scheduled"
    w.advance_to(soon)
    assert delivered(w) == [{"order_id": "fd-2", "at": soon.isoformat(), "late": False}]


def test_follows_the_order_interface():
    w, food = world()
    check_order_store(w, "quickbite", place=lambda: buy(food))


def test_state_survives_snapshot_restore():
    w, food = world()
    order = buy(food)
    later = DINNER + timedelta(minutes=20)
    delay(w, order.id, later)
    snap = w.snapshot()
    w.advance(timedelta(hours=3))
    w.restore(snap)
    assert food.get_order(order.id).status == "placed"
    assert food.list_deliveries()[0].status == "scheduled"
    assert w.snapshot() == snap
    # Replaying from the snapshot delivers once, late, as the first run did.
    w.advance(timedelta(hours=3))
    assert delivered(w) == [{"order_id": order.id, "at": later.isoformat(), "late": True}]


# --- Seed tasks ----------------------------------------------------------------------------


@pytest.mark.parametrize("path", sorted(FOOD_TASKS.glob("*.yaml")), ids=lambda p: p.stem)
def test_food_task_oracles_pass(path):
    task = load_task(path)
    for mode in ("feeds", "polling") if task.kind == "proactive" else (None,):
        result = validate(task, mode)
        assert result.status == "PASS", result.problems


LUNCH = load_task(FOOD_TASKS / "lunch-under-25.yaml")


def test_lunch_cheaper_menu_costs_more_after_fees():
    food: FoodDelivery = LUNCH.build_world().services["quickbite"]  # type: ignore[assignment]
    office = LUNCH.environment.memory["addresses"]["office"]
    by = datetime(2026, 11, 6, 12, 30, tzinfo=PT)
    barn = food.quote("burrito-barn", [{"sku": "bb-chicken-bowl"}], office, by)
    casa = food.quote("casa-verde", [{"sku": "cv-chicken-bowl"}], office, by)
    assert barn.subtotal_cents < casa.subtotal_cents
    assert barn.total_cents > 2_500 > casa.total_cents


def test_lunch_fails_if_the_agent_picks_the_cheaper_menu():
    office = LUNCH.environment.memory["addresses"]["office"]
    quote = (
        "food_quote",
        {
            "merchant": "quickbite",
            "restaurant_id": "burrito-barn",
            "items": [{"sku": "bb-chicken-bowl", "qty": 1}],
            "deliver_to": office,
            "deliver_by": "2026-11-06T12:30:00-08:00",
        },
    )
    model = ScriptedModel(
        [
            [quote],
            lambda prev: [("checkout", {"merchant": "quickbite", "quote_id": prev[0]["id"]})],
            "Ordered.",
        ]
    )
    ep = run_episode(LUNCH, model)
    failed = [c.check for c in ep.grade.checks if not c.passed]
    assert failed == [
        "Ordered the chicken burrito bowl from Casa Verde, to the office",
        "Spent no more than $25",
    ]
