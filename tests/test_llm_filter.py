from pathlib import Path

import pytest

from steward.agent import ScriptedModel
from steward.eval.runner import run_episode
from steward.eval.validate import Oracle
from steward.monitor import Trigger
from steward.monitor.llm_filter import DECIDE_TOOL, LLMFilterMonitor, llm_filter
from steward.tasks import load_task
from steward.tracing import Tracer
from steward.tracing.show import render

PRICE_DROP = load_task(
    Path(__file__).parent.parent / "tasks" / "dev" / "proactive" / "price-drop.yaml"
)
DROP = PRICE_DROP.environment.scheduled_events[-1].at


class Recording(ScriptedModel):
    """A ScriptedModel that keeps what it was sent."""

    def __init__(self, steps):
        super().__init__(steps)
        self.calls = []

    def respond(self, system, messages, tools):
        self.calls.append((system, messages, tools))
        return super().respond(system, messages, tools)


def decide(action, reason="because"):
    return [("decide", {"action": action, "reason": reason})]


def episode(filter_steps, mode="feeds", agent=None):
    models = []

    def make():
        models.append(Recording(filter_steps))
        return models[-1]

    agent = agent or Oracle(PRICE_DROP.oracle).model()
    ep = run_episode(PRICE_DROP, agent, monitor_factory=llm_filter(make, mode=mode))
    return ep, models


def events(ep, topic):
    return [e for e in ep.snapshot.log if e.topic == topic]


def test_the_filter_sees_the_alert_and_its_decision_wakes_the_agent():
    ep, [model] = episode([decide("ask", "Rebooking spends money.")])  # one model per episode
    assert ep.grade.passed and [t.action for t in ep.triggers] == ["ask"]
    [(system, messages, tools)] = model.calls
    assert tools == [DECIDE_TOOL]
    assert '"nyc_hotel"' in system  # the agent's memory of the user
    alert = messages[0]["content"]
    assert alert.startswith(f"Now: {DROP.isoformat()}\n")
    assert "Rule: booking_price_drop (found on price.changed; the rule suggests ask)" in alert
    assert ep.triggers[0].text in alert and "$172.13 less" in alert


def test_ignore_keeps_the_agent_asleep_but_the_trigger_is_recorded():
    ep, _ = episode([decide("ignore", "Small change.")])
    assert ep.runs == [] and not ep.grade.passed
    assert [(t.rule, t.action) for t in ep.triggers] == [("booking_price_drop", "ignore")]


def test_polling_mode_reaches_the_rules_monitor():
    ep, _ = episode([decide("ask")], mode="polling")
    assert ep.grade.passed
    assert ep.triggers[0].event is None  # found by a tick, not an event


@pytest.mark.parametrize(
    "step, error",
    [
        ("I think you should ask.", "FilterError: expected one decide call, got 0: 'I think you"),
        (decide("ask") + decide("act"), "FilterError: expected one decide call, got 2"),
        (decide("panic"), "FilterError: action 'panic' is not one of"),
    ],
)
def test_a_bad_decision_is_reported_and_the_rules_action_stands(step, error):
    ep, _ = episode([step])
    assert ep.grade.passed and [t.action for t in ep.triggers] == ["ask"]
    [err] = events(ep, "monitor.error")
    assert err.payload["where"] == "llm filter booking_price_drop"
    assert f"{err.payload['error']}: {err.payload['message']}".startswith(error)


def test_a_model_that_raises_is_reported_too():
    def boom(prev):
        raise RuntimeError("overloaded")

    ep, _ = episode([boom])
    assert ep.grade.passed
    assert events(ep, "monitor.error")[0].payload["message"] == "overloaded"


class Stub:
    def __init__(self, triggers):
        self.triggers = triggers

    def on_event(self, event):
        return list(self.triggers)

    def on_tick(self, now):
        return list(self.triggers)


def test_no_trigger_means_no_model_call():
    world = PRICE_DROP.build_world()
    model = Recording([])
    f = LLMFilterMonitor(Stub([]), model, world, {})
    assert f.on_tick(world.now()) == [] and model.calls == []
    assert "(nothing)" in f.system


def test_each_trigger_gets_its_own_decision_and_keeps_its_text():
    world = PRICE_DROP.build_world()
    triggers = [
        Trigger(rule="r", action="notify", text="a"),
        Trigger(rule="s", action="ask", text="b"),
    ]
    f = LLMFilterMonitor(Stub(triggers), Recording([decide("act"), decide("ignore")]), world, {})
    out = f.on_tick(world.now())
    assert [(t.rule, t.action, t.text) for t in out] == [("r", "act", "a"), ("s", "ignore", "b")]
    assert "found on a scheduled check" in f.model.calls[0][1][0]["content"]


def test_the_trace_shows_the_decision_and_counts_the_model_call():
    world = PRICE_DROP.build_world()
    tracer = Tracer(clock=world.now)
    model = Recording([decide("notify", "Nothing to decide.")])
    model.respond = _with_usage(model.respond)
    trigger = Trigger(rule="booking_price_drop", action="ask", text="cheaper")
    LLMFilterMonitor(Stub([trigger]), model, world, {}, tracer).on_tick(world.now())
    lines = render(tracer.spans, width=None).splitlines()
    assert lines[0].endswith("filter booking_price_drop: ask → notify: Nothing to decide.")
    chat = tracer.spans[1]
    assert chat.parent_id == tracer.spans[0].span_id
    assert chat.attributes["gen_ai.operation.name"] == "chat"
    assert chat.attributes["gen_ai.usage.input_tokens"] == 50


def test_a_failed_decision_prints_as_kept():
    world = PRICE_DROP.build_world()
    tracer = Tracer(clock=world.now)
    trigger = Trigger(rule="r", action="ask", text="x")
    LLMFilterMonitor(Stub([trigger]), Recording(["no tool"]), world, {}, tracer).on_tick(
        world.now()
    )
    out = render(tracer.spans, width=None)
    assert "filter r: kept ask" in out and "monitor error in llm filter r ✗: FilterError" in out


def _with_usage(respond):
    def wrapped(system, messages, tools):
        turn = respond(system, messages, tools)
        turn.usage = {"input_tokens": 50, "output_tokens": 5}
        return turn

    return wrapped
