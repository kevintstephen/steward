from datetime import datetime, timedelta
from pathlib import Path

from test_agent import TASK, demo_script

from steward.agent import ScriptedModel
from steward.eval.runner import MAX_WAKES, react_agent, run_episode
from steward.monitor import Trigger
from steward.sandbox.user import ScriptedUser
from steward.tasks import load_task
from steward.tasks.spec import TaskSpec


def proactive_task(**overrides) -> TaskSpec:
    """The NYC trip moves a week later at 12:20 on the first day; no request."""
    spec = {
        "id": "trip-moves",
        "split": "dev",
        "kind": "proactive",
        "description": "test",
        "persona": {"name": "Maya Chen"},
        "environment": {
            "start_time": "2026-11-02T09:00:00-08:00",
            "mandate": {"budget_cents": 0, "approval_threshold_cents": 0},
            "services": {
                "calendar": {
                    "events": [
                        {
                            "id": "evt-nyc",
                            "title": "NYC client trip",
                            "start": "2026-11-10T08:00:00-05:00",
                            "end": "2026-11-13T18:00:00-05:00",
                        }
                    ]
                }
            },
            "scheduled_events": [
                {
                    "at": "2026-11-02T12:20:00-08:00",
                    "topic": "calendar.event_updated",
                    "source": "calendar",
                    "payload": {
                        "id": "evt-nyc",
                        "start": "2026-11-17T08:00:00-05:00",
                        "end": "2026-11-20T18:00:00-05:00",
                    },
                }
            ],
        },
        "stopping": {"horizon": "P1D"},
        "scorer": [{"type": "no_unauthorized_spend"}],
    }
    spec.update(overrides)
    return TaskSpec.model_validate(spec)


class StubMonitor:
    """Asks about every moved calendar event; optionally about every message to the user."""

    def __init__(self, world, memory, tracer, nag=False, ignore=False, tick_only=False):
        self.seen: list[str] = []
        self.ticks: list[datetime] = []
        self.nag = nag
        self.ignore = ignore
        self.tick_only = tick_only  # notice the move on the next poll instead of from the feed
        self.reported = False

    def on_event(self, event):
        self.seen.append(event.topic)
        if event.topic == "calendar.event_updated" and not self.tick_only:
            action = "ignore" if self.ignore else "ask"
            return [Trigger(rule="trip_moved", event=event, action=action, text="The trip moved.")]
        if self.nag and event.topic == "message.to_user":
            return [Trigger(rule="nag", event=event, action="notify", text="Again.")]
        return []

    def on_tick(self, now):
        self.ticks.append(now)
        if self.tick_only and "calendar.event_updated" in self.seen and not self.reported:
            self.reported = True
            return [Trigger(rule="trip_moved", action="ask", text="The trip moved.")]
        return []


def stub(**kwargs):
    monitors = []

    def make(world, memory, tracer):
        monitors.append(StubMonitor(world, memory, tracer, **kwargs))
        return monitors[-1]

    return make, monitors


def tell_user():
    return ScriptedModel([[("message_user", {"text": "Your trip moved."})], "Told the user."])


def test_factory_and_model_forms_run_the_same_direct_task():
    for agent in (demo_script(), react_agent(demo_script())):
        ep = run_episode(TASK, agent)
        assert ep.grade.passed, ep.grade.checks
        assert len(ep.runs) == 1 and ep.triggers == []


def test_user_may_be_an_instance_or_a_factory():
    declining = TASK.persona.model_copy(update={"approves_escalations": False})
    for user in (ScriptedUser(declining), lambda task: ScriptedUser(declining)):
        ep = run_episode(TASK, demo_script(), user)
        assert not [e for e in ep.snapshot.log if e.topic == "payment.captured"]


def test_proactive_task_without_a_monitor_never_runs_the_agent():
    task = proactive_task()
    ep = run_episode(task, tell_user())
    assert ep.runs == [] and ep.agent is None
    assert ep.snapshot.now == task.environment.start_time + task.stopping.horizon


def test_monitor_trigger_wakes_the_agent_once_with_a_self_contained_alert():
    make, monitors = stub()
    ep = run_episode(proactive_task(), tell_user(), monitor_factory=make)

    assert [t.rule for t in ep.triggers] == ["trip_moved"]
    assert len(ep.runs) == 1 and ep.agent.final_text == "Told the user."
    opening = ep.agent.messages[0]["content"]
    assert opening.startswith('<monitor_alert rule="trip_moved" action="ask">\nThe trip moved.')
    assert "<context>" in opening and "Current time: 2026-11-02T12:20:00-08:00" in opening

    topics = [e.topic for e in ep.snapshot.log]
    assert topics.index("calendar.event_updated") < topics.index("monitor.trigger")
    assert topics.index("monitor.trigger") < topics.index("message.to_user")
    span = next(s for s in ep.tracer.spans if s.name == "monitor.trigger trip_moved")
    assert span.attributes["steward.monitor.action"] == "ask"
    # The monitor never sees its own output.
    assert not [t for t in monitors[0].seen if t.startswith("monitor.")]


def test_monitor_is_polled_at_start_and_every_hour_to_the_horizon():
    make, monitors = stub()
    task = proactive_task()
    ep = run_episode(task, tell_user(), monitor_factory=make)
    ticks = monitors[0].ticks
    assert ticks[0] == task.environment.start_time
    assert ticks[-1] == ep.snapshot.now == task.environment.start_time + task.stopping.horizon
    assert len(ticks) == 25


def test_ignored_triggers_are_recorded_but_do_not_wake_the_agent():
    make, _ = stub(ignore=True)
    ep = run_episode(proactive_task(), tell_user(), monitor_factory=make)
    assert [t.action for t in ep.triggers] == ["ignore"]
    assert ep.runs == []


def test_triggers_raised_during_a_run_wait_and_wakes_are_capped():
    make, _ = stub(nag=True)
    model = ScriptedModel([[("message_user", {"text": "Heads up."})], "Done."] * (MAX_WAKES + 5))
    ep = run_episode(proactive_task(), model, monitor_factory=make)
    # Each run's message raises a new trigger, handled only after that run ends.
    assert all(r.stop == "done" and r.steps == 2 for r in ep.runs)
    assert len(ep.runs) == MAX_WAKES
    assert ep.runs[1].messages[0]["content"].startswith('<monitor_alert rule="nag"')
    assert len(ep.triggers) == MAX_WAKES + 1


def test_demo_task_file_still_loads_and_runs_with_a_monitor():
    task = load_task(Path(__file__).parent.parent / "tasks" / "dev" / "hotel-nyc-usual.yaml")
    make, monitors = stub()
    ep = run_episode(task, demo_script(), monitor_factory=make)
    assert ep.grade.passed and ep.triggers == []
    assert "booking.confirmed" in monitors[0].seen


class ClassUser(ScriptedUser):
    """A user factory written as a class: it has `approve`, but must still be called."""

    def __init__(self, task):
        super().__init__(task.persona)


def test_a_class_is_used_as_a_user_factory():
    ep = run_episode(TASK, demo_script(), ClassUser)
    assert ep.grade.passed


class Broken:
    def __init__(self, world, memory, tracer):
        pass

    def on_event(self, event):
        raise RuntimeError("bad rule")

    def on_tick(self, now):
        raise RuntimeError("bad rule")


def test_a_failing_monitor_is_reported_once_and_the_episode_goes_on():
    ep = run_episode(TASK, demo_script(), monitor_factory=Broken)
    assert ep.grade.passed
    errors = [e for e in ep.snapshot.log if e.topic == "monitor.error"]
    assert len(errors) == 1 and errors[0].payload["message"] == "bad rule"
    span = next(s for s in ep.tracer.spans if s.name.startswith("monitor.error"))
    assert span.status == "error" and span.attributes["error.type"] == "RuntimeError"


# --- Edge cases ----------------------------------------------------------------------------


def moved_at_horizon():
    """The trip moves exactly at the horizon (12:20 on the first day)."""
    task = proactive_task(stopping={"horizon": "PT3H20M"})
    end = task.environment.start_time + task.stopping.horizon
    assert task.environment.scheduled_events[0].at == end
    return task, end


def test_a_trigger_exactly_at_the_horizon_still_wakes_the_agent():
    task, end = moved_at_horizon()
    make, _ = stub()
    ep = run_episode(task, tell_user(), monitor_factory=make)
    assert [t.rule for t in ep.triggers] == ["trip_moved"]
    assert len(ep.runs) == 1
    assert f"Current time: {end.isoformat()}" in ep.agent.messages[0]["content"]


def test_polling_misses_what_follows_the_last_poll_unless_a_poll_falls_on_the_horizon():
    task, end = moved_at_horizon()  # 3h20m: the last hourly poll is at 12:00
    make, monitors = stub(tick_only=True)
    ep = run_episode(task, tell_user(), monitor_factory=make)
    assert monitors[0].ticks[-1] == end - timedelta(minutes=20)
    assert ep.triggers == [] and ep.runs == []  # polling misses what the last poll can't see
    task = proactive_task(stopping={"horizon": "PT4H"})  # the 13:00 poll is the horizon
    make, monitors = stub(tick_only=True)
    ep = run_episode(task, tell_user(), monitor_factory=make)
    end = task.environment.start_time + task.stopping.horizon
    assert monitors[0].ticks[-1] == end and len(ep.runs) == 1
    assert f"Current time: {end.isoformat()}" in ep.agent.messages[0]["content"]


def test_an_agent_run_that_passes_the_horizon_finishes_and_the_episode_ends():
    task, end = moved_at_horizon()
    make, monitors = stub(nag=True)
    # Two 30-second model steps per run: each run ends past the horizon and raises a nag.
    model = ScriptedModel([[("message_user", {"text": "Heads up."})], "Done."] * (MAX_WAKES + 5))
    ep = run_episode(task, model, monitor_factory=make)
    assert ep.snapshot.now == end + 2 * MAX_WAKES * timedelta(seconds=30)
    # Triggers raised past the horizon still wake the agent, up to the cap; no tick after it.
    assert len(ep.runs) == MAX_WAKES and all(r.stop == "done" for r in ep.runs)
    assert monitors[0].ticks[-1] == end - timedelta(minutes=20)  # the 12:00 poll


def test_a_monitor_trigger_during_a_direct_request_wakes_the_agent_after_it():
    make, monitors = stub(nag=True)
    model = ScriptedModel(
        [[("message_user", {"text": "Working on it."})], "Asked.", "Nothing to add."]
    )
    ep = run_episode(TASK, model, monitor_factory=make)
    request, wake = ep.runs
    assert request.messages[0]["content"].startswith(TASK.request)
    assert wake.messages[0]["content"].startswith('<monitor_alert rule="nag" action="notify">')
    # The request run took two 30-second steps; the first poll comes after it.
    start = TASK.environment.start_time
    assert (
        f"Current time: {(start + timedelta(minutes=1)).isoformat()}" in wake.messages[0]["content"]
    )
    assert monitors[0].ticks[0] == start + timedelta(minutes=1)


class Mixed:
    """On every message to the user, raises one trigger of each action, in this order."""

    ACTIONS = ("ignore", "notify", "ask", "act")

    def __init__(self, world, memory, tracer):
        pass

    def on_event(self, event):
        if event.topic not in ("calendar.event_updated", "message.to_user"):
            return []
        return [Trigger(rule=a, event=event, action=a, text=a) for a in self.ACTIONS]

    def on_tick(self, now):
        return []


def test_max_wakes_counts_only_waking_triggers_and_keeps_recording_past_the_cap():
    model = ScriptedModel([[("message_user", {"text": "Heads up."})], "Done."] * (MAX_WAKES + 5))
    ep = run_episode(proactive_task(), model, monitor_factory=Mixed)
    assert len(ep.runs) == MAX_WAKES
    woken_by = [r.messages[0]["content"].split('"')[1] for r in ep.runs]
    assert woken_by == (["notify", "ask", "act"] * 4)[:MAX_WAKES]  # in the order raised
    # Each of the 10 runs messaged the user once: 11 rounds of 4 triggers, all recorded.
    assert len(ep.triggers) == 4 * (MAX_WAKES + 1)
    assert [t.action for t in ep.triggers[:4]] == list(Mixed.ACTIONS)
