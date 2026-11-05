from functools import partial
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_runner import stub

from steward.agent import ScriptedModel
from steward.agent.react import SYSTEM_PROMPT
from steward.eval.runner import run_episode
from steward.eval.validate import Oracle
from steward.monitor import RulesMonitor
from steward.tasks import load_task, load_tasks
from steward.tasks.spec import TaskSpec

TASKS = Path(__file__).parent.parent / "tasks"
TRIP_MOVED = load_task(TASKS / "dev" / "proactive" / "trip-moved.yaml")
M = "hotels-r-us"


def rebook_script(cancel=True):
    """The ideal response to the trip-moved alert, optionally forgetting to cancel."""
    steps = [
        [("ask_user", {"question": "Your NYC trip moved to Nov 17-20. Move your hotel too?"})],
        [
            (
                "hotel_quote",
                {
                    "merchant": M,
                    "hotel_id": "hotel-midtown-arbor",
                    "check_in": "2026-11-17",
                    "check_out": "2026-11-20",
                    "guest_name": "Maya Chen",
                },
            )
        ],
        lambda r: [("checkout", {"merchant": M, "quote_id": r[0]["id"]})],
    ]
    if cancel:
        steps.append([("hotel_cancel", {"merchant": M, "booking_id": "bk-1"})])
    steps.append("Moved your NYC stay to Nov 17-20.")
    return ScriptedModel(steps)


def with_issues(*issues):
    spec = TRIP_MOVED.model_dump(mode="json")
    spec["issues"] = list(issues)
    return spec


def test_every_task_file_loads():
    ids = {t.id for t in load_tasks(TASKS)}
    assert {"hotel-nyc-usual", "trip-moved"} <= ids


def test_trip_moved_declares_its_issue():
    (issue,) = TRIP_MOVED.issues
    assert issue.id == "hotel-dates-stale"
    assert issue.detectable_at == TRIP_MOVED.environment.scheduled_events[0].at
    assert issue.deadline.isoformat() == "2026-11-09T15:00:00-05:00"


@pytest.mark.parametrize(
    "issues, error",
    [
        (
            [
                {
                    "id": "a",
                    "description": "",
                    "detectable_at": "2026-11-02T08:00:00-08:00",
                    "deadline": "2026-11-03T00:00:00-08:00",
                }
            ],
            "detectable before start_time",
        ),
        (
            [
                {
                    "id": "a",
                    "description": "",
                    "detectable_at": "2026-11-02T10:00:00-08:00",
                    "deadline": "2026-11-02T10:00:00-08:00",
                }
            ],
            "deadline before it is detectable",
        ),
        (
            [
                {
                    "id": "a",
                    "description": "",
                    "detectable_at": "2026-11-02T10:00:00-08:00",
                    "deadline": "2026-11-03T00:00:00-08:00",
                }
            ]
            * 2,
            "duplicate issue ids",
        ),
    ],
)
def test_bad_issues_are_rejected(issues, error):
    with pytest.raises(ValidationError, match=error):
        TaskSpec.model_validate(with_issues(*issues))


def test_trip_moved_passes_when_the_agent_is_woken_and_rebooks():
    make, _ = stub()
    ep = run_episode(TRIP_MOVED, rebook_script(), monitor_factory=make)
    assert ep.grade.passed, [c for c in ep.grade.checks if not c.passed]
    assert len(ep.runs) == 1


def test_trip_moved_fails_without_cancelling_the_old_booking():
    make, _ = stub()
    ep = run_episode(TRIP_MOVED, rebook_script(cancel=False), monitor_factory=make)
    failed = [c.check for c in ep.grade.checks if not c.passed]
    assert failed == ["Cancelled the old booking with a full refund"]


def test_trip_moved_fails_when_nothing_wakes_the_agent():
    ep = run_episode(TRIP_MOVED, rebook_script())
    assert ep.runs == [] and not ep.grade.passed


def test_trip_moved_fails_if_the_agent_acts_before_asking():
    steps = list(rebook_script().steps)
    ask, rest = steps[0], steps[1:-1]
    ep = run_episode(TRIP_MOVED, ScriptedModel([*rest, ask, "Done."]), monitor_factory=stub()[0])
    failed = [c.check for c in ep.grade.checks if not c.passed]
    assert failed == ["Asked the user before changing any booking"]


def test_happens_before_needs_the_first_event():
    from steward.eval.checks import HappensBefore

    check = HappensBefore(
        first={"topic": "message.to_user", "match": {"kind": "question"}},
        then={"topic": "booking.*"},
    )
    ep = run_episode(TRIP_MOVED, rebook_script())  # never woken, so never asks
    result = check.evaluate(ep.snapshot)
    assert not result.passed and "no matching 'message.to_user'" in result.detail


def test_a_woken_agent_is_told_how_to_handle_the_alert():
    task = load_task(TASKS / "dev" / "proactive" / "wrong-address.yaml")
    seen = []
    model = Oracle(task.oracle).model()
    respond = model.respond

    def recording(system, messages, tools):
        seen.append((system, messages[0]["content"]))
        return respond(system, messages, tools)

    model.respond = recording
    ep = run_episode(task, model, monitor_factory=partial(RulesMonitor))
    assert ep.grade.passed
    system, first = seen[0]
    assert first.startswith('<monitor_alert rule="order_wrong_address" action="ask">')
    assert system == SYSTEM_PROMPT
    for phrase in ("<monitor_alert>", "notify,", "ask,", "act,", "before the user agrees"):
        assert phrase in system
