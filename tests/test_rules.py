from datetime import UTC, datetime

import pytest

from steward.monitor import RULES, Finding, Rule, RulesMonitor, register
from steward.monitor.rules import load_rules
from steward.sandbox.events import Event
from steward.sandbox.world import World

START = datetime(2026, 11, 2, 17, tzinfo=UTC)


class Countdown(Rule):
    """Reports one problem whose key changes when `self.version` changes."""

    name = "countdown"
    topics = ("price.",)

    def __init__(self, world, memory):
        super().__init__(world, memory)
        self.version = 1
        self.checks = 0

    def check(self):
        self.checks += 1
        return [Finding((self.version,), f"version {self.version}", action="notify")]


@pytest.fixture
def countdown(monkeypatch):
    monkeypatch.setitem(RULES, Countdown.name, Countdown)
    world = World(START)
    monitor = RulesMonitor(world, {}, rules=["countdown"])
    return world, monitor, monitor.rules[0]


def test_builtin_rules_are_found_automatically():
    assert {"order_wrong_address", "booking_trip_mismatch"} <= set(load_rules())


def test_a_new_rule_plugs_in_and_each_finding_is_raised_once(countdown):
    world, monitor, rule = countdown
    (trigger,) = monitor.on_tick(world.now())
    assert (trigger.rule, trigger.action, trigger.text) == ("countdown", "notify", "version 1")
    assert monitor.on_tick(world.now()) == []
    rule.version = 2
    assert [t.text for t in monitor.on_tick(world.now())] == ["version 2"]


def test_feeds_recheck_a_rule_only_on_its_topics(countdown):
    _world, monitor, rule = countdown
    monitor.on_event(Event(at=START, topic="calendar.event_updated"))
    assert rule.checks == 0
    (trigger,) = monitor.on_event(Event(at=START, topic="price.changed"))
    assert rule.checks == 1 and trigger.event.topic == "price.changed"


def test_unknown_rule_names_are_rejected():
    with pytest.raises(ValueError, match="unknown monitor rules: \\['nope'\\]"):
        RulesMonitor(World(START), {}, rules=["nope"])


def test_two_rules_cannot_share_a_name(monkeypatch):
    monkeypatch.setitem(RULES, Countdown.name, Countdown)

    class Impostor(Rule):
        name = "countdown"

    with pytest.raises(ValueError, match="two monitor rules are named 'countdown'"):
        register(Impostor)


class Exploding(Rule):
    name = "exploding"

    def check(self):
        raise KeyError("check_in")


def test_a_failing_rule_is_reported_once_and_others_keep_running(monkeypatch):
    monkeypatch.setitem(RULES, Countdown.name, Countdown)
    monkeypatch.setitem(RULES, Exploding.name, Exploding)
    world = World(START)
    monitor = RulesMonitor(world, {}, rules=["exploding", "countdown"])
    assert [t.rule for t in monitor.on_tick(world.now())] == ["countdown"]
    monitor.on_tick(world.now())
    errors = [e for e in world.bus.log if e.topic == "monitor.error"]
    assert len(errors) == 1 and errors[0].payload["where"] == "rule exploding"
