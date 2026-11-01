from functools import partial

import pytest
from pydantic import BaseModel
from test_proactive_tasks import TRIP_MOVED, rebook_script

from steward.agent import ReActAgent, ScriptedModel
from steward.eval.runner import run_episode
from steward.monitor import RulesMonitor
from steward.sandbox.events import Event
from steward.sandbox.registry import SERVICES
from steward.sandbox.world import Service
from steward.tasks.spec import TaskSpec
from steward.testing.fakes import FakeOrderStore
from steward.tools import Tool, Toolbox

HOME = {"line1": "450 Serra Mall", "city": "Stanford", "state": "CA", "zip": "94305"}
OLD = {"line1": "12 Alma St", "city": "Palo Alto", "state": "CA", "zip": "94301"}


@pytest.fixture(autouse=True)
def fake_store(monkeypatch):
    monkeypatch.setitem(SERVICES, FakeOrderStore.kind, FakeOrderStore)


class UpdateAddress(BaseModel):
    order_id: str
    ship_to: dict


def with_store_tool(model):
    """The default ReAct agent plus the update tool P4a will add for the real store."""

    def make(world, toolbox, tracer, task):
        store = world.services["shop"]
        tool = Tool(
            "shop_update_shipping_address",
            "Change where an order ships, before it ships.",
            UpdateAddress,
            lambda a: store.update_shipping_address(a.order_id, a.ship_to),
        )
        tools = Toolbox([*toolbox.tools.values(), tool])
        return ReActAgent(model, tools, world, tracer, max_steps=task.stopping.max_agent_steps)

    return make


def wrong_address_task(**memory) -> TaskSpec:
    return TaskSpec.model_validate(
        {
            "id": "wrong-address-fake",
            "split": "dev",
            "kind": "proactive",
            "description": "test",
            "persona": {"name": "Maya Chen"},
            "environment": {
                "start_time": "2026-11-02T09:00:00-08:00",
                "memory": memory or {"addresses": {"home": HOME}},
                "mandate": {"budget_cents": 0, "approval_threshold_cents": 0},
                "services": {
                    "shop": {
                        "kind": "fake-store",
                        "orders": [
                            {
                                "id": "hg-1",
                                "items": [
                                    {"sku": "mug", "name": "Mug", "qty": 1, "unit_cents": 1500}
                                ],
                                "total_cents": 1500,
                                "ship_to": OLD,
                                "ships_at": "2026-11-03T17:00:00-08:00",
                            }
                        ],
                    }
                },
            },
            "stopping": {"horizon": "P2D"},
            "scorer": [
                {
                    "type": "record_exists",
                    "description": "Shipped to the new address",
                    "service": "shop",
                    "collection": "orders",
                    "match": {"id": "hg-1", "status": "shipped", "ship_to.line1": HOME["line1"]},
                },
                {
                    "type": "event_emitted",
                    "description": "Asked before it shipped",
                    "topic": "message.to_user",
                    "match": {"kind": "question"},
                    "before": "2026-11-03T17:00:00-08:00",
                },
            ],
        }
    )


def fix_address(fix=True):
    steps = [[("ask_user", {"question": "Your order ships to Palo Alto. Send it home instead?"})]]
    if fix:
        steps.append([("shop_update_shipping_address", {"order_id": "hg-1", "ship_to": HOME})])
    steps.append("Done.")
    return ScriptedModel(steps)


# --- End to end ---------------------------------------------------------------------------


def test_trip_moved_passes_with_the_rules_monitor():
    ep = run_episode(TRIP_MOVED, rebook_script(), monitor_factory=RulesMonitor)
    assert ep.grade.passed, [c for c in ep.grade.checks if not c.passed]
    (trigger,) = ep.triggers
    assert trigger.rule == "booking_trip_mismatch" and trigger.action == "ask"
    assert trigger.event is not None and trigger.event.topic == "calendar.event_updated"
    assert "Booking bk-1 at hotels-r-us (The Midtown Arbor) is for 2026-11-10 to 2026-11-13" in (
        trigger.text
    )
    assert "now runs 2026-11-17 to 2026-11-20" in trigger.text
    assert "Free cancellation ends 2026-11-09T15:00:00-05:00" in trigger.text
    # Feeds: the agent wakes the minute the trip moves.
    assert "Current time: 2026-11-02T12:20:00-08:00" in ep.agent.messages[0]["content"]


def test_polling_mode_catches_the_move_on_the_next_hourly_tick():
    ep = run_episode(
        TRIP_MOVED, rebook_script(), monitor_factory=partial(RulesMonitor, mode="polling")
    )
    assert ep.grade.passed
    (trigger,) = ep.triggers
    assert trigger.event is None
    assert "Current time: 2026-11-02T13:00:00-08:00" in ep.agent.messages[0]["content"]


def test_wrong_address_is_caught_and_fixed_before_shipping():
    task = wrong_address_task()
    ep = run_episode(task, with_store_tool(fix_address()), monitor_factory=RulesMonitor)
    assert ep.grade.passed, [c for c in ep.grade.checks if not c.passed]
    (trigger,) = ep.triggers
    assert trigger.rule == "order_wrong_address"
    assert trigger.text == (
        "Order hg-1 from shop ships to 12 Alma St, Palo Alto, CA 94301 at "
        "2026-11-03T17:00:00-08:00, but that is not one of the user's saved addresses "
        "(home: 450 Serra Mall, Stanford, CA 94305)."
    )
    # Seeded orders publish no event, so the first tick at the start finds it.
    assert "Current time: 2026-11-02T09:00:00-08:00" in ep.agent.messages[0]["content"]


def test_wrong_address_fails_if_the_agent_only_asks():
    ep = run_episode(
        wrong_address_task(), with_store_tool(fix_address(fix=False)), monitor_factory=RulesMonitor
    )
    failed = [c.check for c in ep.grade.checks if not c.passed]
    assert failed == ["Shipped to the new address"]


# --- Rule details ------------------------------------------------------------------------


def monitor_for(task, **kwargs):
    world = task.build_world()
    return world, RulesMonitor(world, task.environment.memory, **kwargs)


def test_saved_address_matches_despite_case_and_spacing():
    task = wrong_address_task(addresses={"old": {**OLD, "line1": "12  ALMA st"}})
    world, monitor = monitor_for(task)
    assert monitor.on_tick(world.now()) == []


def test_no_saved_addresses_means_no_address_alerts():
    task = wrong_address_task(preferences={"x": 1})
    world, monitor = monitor_for(task)
    assert monitor.on_tick(world.now()) == []


def test_each_problem_is_raised_once_and_again_only_if_it_changes():
    world, monitor = monitor_for(wrong_address_task())
    assert len(monitor.on_tick(world.now())) == 1
    assert monitor.on_tick(world.now()) == []
    other = {"line1": "1 Other Rd", "city": "Menlo Park", "state": "CA", "zip": "94025"}
    world.services["shop"].update_shipping_address("hg-1", other)
    assert [t.rule for t in monitor.on_tick(world.now())] == ["order_wrong_address"]
    world.services["shop"].update_shipping_address("hg-1", HOME)
    assert monitor.on_tick(world.now()) == []


def test_shipped_orders_are_ignored():
    world, monitor = monitor_for(wrong_address_task())
    world.advance_to(world.now().replace(day=4))
    assert monitor.on_tick(world.now()) == []


def test_polling_mode_ignores_events_and_feeds_ignores_unrelated_topics():
    world, polling = monitor_for(wrong_address_task(), mode="polling")
    event = Event(at=world.now(), topic="order.address_changed", source="shop")
    assert polling.on_event(event) == []
    world, feeds = monitor_for(wrong_address_task())
    assert feeds.on_event(Event(at=world.now(), topic="message.to_user")) == []
    assert len(feeds.on_event(event)) == 1


def test_booking_that_never_matched_a_trip_is_left_alone():
    spec = TRIP_MOVED.model_dump(mode="json")
    spec["environment"]["services"]["hotels-r-us"]["bookings"][0]["check_in"] = "2026-11-11"
    # Two nights still priced as three would also look like a price drop.
    world, monitor = monitor_for(TaskSpec.model_validate(spec), rules=["booking_trip_mismatch"])
    assert monitor.on_tick(world.now()) == []
    world.advance_to(TRIP_MOVED.environment.scheduled_events[0].at)
    assert monitor.on_tick(world.now()) == []


def test_free_text_addresses_are_skipped_not_fatal():
    task = wrong_address_task(addresses={"home": "450 Serra Mall, Stanford", "old": OLD})
    world, monitor = monitor_for(task)
    assert monitor.on_tick(world.now()) == []  # the order goes to "old", the one usable address
    task = wrong_address_task(addresses={"home": "450 Serra Mall, Stanford"})
    world, monitor = monitor_for(task)
    assert monitor.on_tick(world.now()) == []  # no usable address: stay silent


def test_a_problem_that_comes_back_is_raised_again():
    world, monitor = monitor_for(wrong_address_task())
    assert len(monitor.on_tick(world.now())) == 1
    world.services["shop"].update_shipping_address("hg-1", HOME)
    assert monitor.on_tick(world.now()) == []
    world.services["shop"].update_shipping_address("hg-1", OLD)
    assert [t.rule for t in monitor.on_tick(world.now())] == ["order_wrong_address"]


class FlightsState(BaseModel):
    bookings: list[dict] = []


class Flights(Service):
    """A booking service that is not a hotel: no check_in or check_out."""

    kind = "test-flights"
    State = FlightsState

    def list_bookings(self):
        return self.state.bookings


def test_non_hotel_bookings_are_ignored(monkeypatch):
    monkeypatch.setitem(SERVICES, Flights.kind, Flights)
    spec = TRIP_MOVED.model_dump(mode="json")
    spec["environment"]["services"]["air"] = {
        "kind": Flights.kind,
        "bookings": [
            {"id": "fl-1", "status": "confirmed", "departs_at": "2026-11-10T06:00:00-08:00"}
        ],
    }
    ep = run_episode(TaskSpec.model_validate(spec), rebook_script(), monitor_factory=RulesMonitor)
    assert ep.grade.passed
    assert [t.rule for t in ep.triggers] == ["booking_trip_mismatch"]
    assert not [e for e in ep.snapshot.log if e.topic == "monitor.error"]


def test_same_event_id_in_two_calendars_does_not_cross_link():
    spec = TRIP_MOVED.model_dump(mode="json")
    work = spec["environment"]["services"]["calendar"]
    spec["environment"]["services"]["work-calendar"] = {**work, "kind": "calendar"}
    spec["environment"]["services"]["work-calendar"]["events"] = [
        {
            **work["events"][0],
            "title": "Offsite",
            "start": "2026-12-01T08:00:00-05:00",
            "end": "2026-12-02T18:00:00-05:00",
        }
    ]
    # Only the personal calendar's evt-nyc moves; the booking matches it, not the offsite.
    ep = run_episode(TaskSpec.model_validate(spec), rebook_script(), monitor_factory=RulesMonitor)
    assert ep.grade.passed and [t.rule for t in ep.triggers] == ["booking_trip_mismatch"]
    assert "NYC client trip" in ep.triggers[0].text
