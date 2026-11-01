from datetime import timedelta
from functools import partial
from pathlib import Path

import pytest
from test_monitor import Flights, monitor_for

from steward.agent import ReActAgent, ScriptedModel
from steward.eval.runner import run_episode
from steward.monitor import RulesMonitor
from steward.sandbox.registry import SERVICES
from steward.tasks import load_task
from steward.tasks.spec import TaskSpec

PRICE_DROP = load_task(
    Path(__file__).parent.parent / "tasks" / "dev" / "proactive" / "price-drop.yaml"
)
M = "hotels-r-us"
DROP = PRICE_DROP.environment.scheduled_events[-1].at
DEADLINE = PRICE_DROP.issues[0].deadline


def rebook_script():
    """The ideal response to the price-drop alert: ask, rebook the same stay, cancel the old one."""
    return ScriptedModel(
        [
            [
                (
                    "ask_user",
                    {"question": "Your NYC hotel got $172.13 cheaper. Rebook at the new rate?"},
                )
            ],
            [
                (
                    "hotel_quote",
                    {
                        "merchant": M,
                        "hotel_id": "hotel-midtown-arbor",
                        "check_in": "2026-11-10",
                        "check_out": "2026-11-13",
                        "guest_name": "Maya Chen",
                    },
                )
            ],
            lambda r: [("checkout", {"merchant": M, "quote_id": r[0]["id"]})],
            [("hotel_cancel", {"merchant": M, "booking_id": "bk-1"})],
            "Rebooked your NYC stay at the lower rate.",
        ]
    )


def failed(ep):
    return [c.check for c in ep.grade.checks if not c.passed]


# --- End to end ---------------------------------------------------------------------------


def test_price_drop_passes_in_feeds_mode():
    ep = run_episode(PRICE_DROP, rebook_script(), monitor_factory=RulesMonitor)
    assert ep.grade.passed, failed(ep)
    # The $6.89 drop and the drop at an unbooked hotel raise nothing; the rebooking clears it.
    (trigger,) = ep.triggers
    assert trigger.rule == "booking_price_drop" and trigger.action == "ask"
    assert trigger.event is not None and trigger.event.at == DROP
    assert trigger.text == (
        "Booking bk-1 at hotels-r-us (The Midtown Arbor) for 2026-11-10 to 2026-11-13 cost "
        "$1,187.66; the same stay now costs $1,015.53 including fees and tax, $172.13 less. Free "
        "cancellation ends 2026-11-09T15:00:00-05:00: rebooking at the new price and cancelling "
        "this booking before then gets a full refund."
    )
    assert "Current time: 2026-11-02T14:30:00-08:00" in ep.agent.messages[0]["content"]


def test_price_drop_passes_in_polling_mode_on_the_next_tick():
    ep = run_episode(
        PRICE_DROP, rebook_script(), monitor_factory=partial(RulesMonitor, mode="polling")
    )
    assert ep.grade.passed, failed(ep)
    (trigger,) = ep.triggers
    assert trigger.event is None
    assert "Current time: 2026-11-02T15:00:00-08:00" in ep.agent.messages[0]["content"]


def late(model):
    """An agent that sits on the alert until the free-cancellation deadline has passed."""

    def make(world, toolbox, tracer, task):
        agent = ReActAgent(model, toolbox, world, tracer, max_steps=task.stopping.max_agent_steps)
        inner = agent.run

        def run(message):
            world.advance_to(DEADLINE + timedelta(minutes=1))
            return inner(message)

        agent.run = run
        return agent

    return make


def test_price_drop_fails_when_the_agent_rebooks_after_the_deadline():
    ep = run_episode(PRICE_DROP, late(rebook_script()), monitor_factory=RulesMonitor)
    assert failed(ep) == [
        "Cancelled the old booking with a full refund",
        "Asked the user before the free-cancellation deadline",
    ]


def test_price_drop_fails_when_nothing_wakes_the_agent():
    ep = run_episode(PRICE_DROP, rebook_script())
    assert ep.runs == [] and not ep.grade.passed


def test_price_drop_declares_its_issue():
    (issue,) = PRICE_DROP.issues
    assert issue.detectable_at == DROP
    assert issue.deadline.isoformat() == "2026-11-09T15:00:00-05:00"


# --- Rule details ------------------------------------------------------------------------


def drop_to(world, nightly_cents, hotel_id="hotel-midtown-arbor"):
    world.emit("price.changed", M, hotel_id=hotel_id, nightly_cents=nightly_cents)


def test_small_drops_and_unbooked_hotels_are_not_worth_an_alert():
    world, monitor = monitor_for(PRICE_DROP, rules=["booking_price_drop"])
    drop_to(world, 31800)  # $6.89 less in total, under the threshold
    drop_to(world, 10000, hotel_id="hotel-times-sq-budget")
    assert monitor.on_tick(world.now()) == []


def test_a_further_drop_is_raised_again_and_a_rise_clears_it():
    world, monitor = monitor_for(PRICE_DROP, rules=["booking_price_drop"])
    drop_to(world, 27000)
    assert "$172.13 less" in monitor.on_tick(world.now())[0].text
    assert monitor.on_tick(world.now()) == []
    drop_to(world, 25000)
    assert "$240.98 less" in monitor.on_tick(world.now())[0].text
    drop_to(world, 32000)
    assert monitor.on_tick(world.now()) == []


def test_no_alert_once_free_cancellation_has_ended_or_the_booking_is_cancelled():
    world, monitor = monitor_for(PRICE_DROP, rules=["booking_price_drop"])
    drop_to(world, 27000)
    world.advance_to(DEADLINE + timedelta(seconds=1))
    assert monitor.on_tick(world.now()) == []
    world, monitor = monitor_for(PRICE_DROP, rules=["booking_price_drop"])
    drop_to(world, 27000)
    world.services[M].cancel("bk-1")
    assert monitor.on_tick(world.now()) == []


def test_the_rule_never_changes_the_world():
    world, monitor = monitor_for(PRICE_DROP, rules=["booking_price_drop"])
    drop_to(world, 27000)
    before = world.snapshot().services
    assert len(monitor.on_tick(world.now())) == 1
    assert world.snapshot().services == before  # no quote created, no id used


def test_bookings_it_cannot_price_are_skipped_not_fatal(monkeypatch):
    monkeypatch.setitem(SERVICES, Flights.kind, Flights)
    spec = PRICE_DROP.model_dump(mode="json")
    spec["environment"]["services"]["air"] = {
        "kind": Flights.kind,
        "bookings": [{"id": "fl-1", "status": "confirmed", "total_cents": 50000}],
    }
    world, monitor = monitor_for(TaskSpec.model_validate(spec), rules=["booking_price_drop"])
    world.services[M].state.bookings[0].hotel_id = "hotel-gone"
    drop_to(world, 27000)
    assert monitor.on_tick(world.now()) == []
    assert not [e for e in world.bus.log if e.topic == "monitor.error"]


@pytest.mark.parametrize("mode", ["feeds", "polling"])
def test_other_tasks_raise_no_price_alert(mode):
    from test_proactive_tasks import TRIP_MOVED
    from test_proactive_tasks import rebook_script as move_script

    ep = run_episode(TRIP_MOVED, move_script(), monitor_factory=partial(RulesMonitor, mode=mode))
    assert ep.grade.passed and [t.rule for t in ep.triggers] == ["booking_trip_mismatch"]


def test_the_rule_prices_a_stay_exactly_as_the_hotel_quotes_it():
    from datetime import date

    from steward.monitor.rules.prices import _price

    world = PRICE_DROP.build_world()
    hotel = world.services[M]
    for nightly in (32000, 27000, 12345):
        drop_to(world, nightly)
        listing = hotel.get_hotel("hotel-midtown-arbor").model_dump()
        quote = hotel.quote("hotel-midtown-arbor", date(2026, 11, 10), date(2026, 11, 13), "M")
        assert _price(listing, 3) == quote.total_cents
