import re
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from steward.eval.validate import main, validate
from steward.tasks import load_task
from steward.tasks.spec import TaskSpec

TASKS = Path(__file__).parent.parent / "tasks"
PRICE_DROP = TASKS / "dev" / "proactive" / "price-drop.yaml"


def spec(path=PRICE_DROP):
    return yaml.safe_load(path.read_text())


def broken(tmp_path, edit, path=PRICE_DROP):
    """Write a copy of a task with its oracle edited by `edit(oracle)`; return its path."""
    data = spec(path)
    edit(data["oracle"])
    out = tmp_path / path.name
    out.write_text(yaml.safe_dump(data))
    return out


def test_every_lane_a_oracle_passes_in_both_modes(capsys):
    assert main([str(TASKS)]) == 0
    out = capsys.readouterr().out
    for task in ("price-drop", "trip-moved"):
        assert f"PASS  {task} (feeds)" in out and f"PASS  {task} (polling)" in out
    assert "SKIP  hotel-nyc-usual: no oracle" in out
    # Every run passed, however many tasks other lanes have added under tasks/.
    passed, ran = map(int, re.search(r"(\d+)/(\d+) oracle runs passed", out).groups())
    assert passed == ran >= 4


def test_a_bad_reference_names_the_step_and_what_was_there(tmp_path, capsys):
    path = broken(tmp_path, lambda o: o[2][0][1].update(quote_id="$prev[0].quote_id"))
    assert main([str(path), "--monitor", "feeds"]) == 1
    out = capsys.readouterr().out
    assert "ERROR price-drop (feeds)" in out
    assert "x oracle step 3: $prev[0].quote_id: no 'quote_id' in {'id': 'q-10'" in out


@pytest.mark.parametrize(
    "ref, error",
    [
        ("$prev[1].id", "$prev[1].id: the previous step returned 1 result(s)"),
        ("$prev.id", "'$prev.id' is not a reference like $prev[0].id"),
    ],
)
def test_malformed_references_are_errors(tmp_path, ref, error):
    path = broken(tmp_path, lambda o: o[2][0][1].update(quote_id=ref))
    result = validate(load_task(path))
    assert result.status == "ERROR" and result.problems == [f"oracle step 3: {error}"]


def test_a_tool_error_fails_even_if_the_checks_pass(tmp_path):
    def edit(o):
        o.insert(1, [["hotel_cancel", {"merchant": "hotels-r-us", "booking_id": "bk-nope"}]])

    result = validate(load_task(broken(tmp_path, edit)))
    assert result.status == "FAIL"
    assert result.problems == [
        "oracle call hotel_cancel returned an error: not_found: no booking 'bk-nope'"
    ]


def test_a_missing_step_fails_with_the_check_that_caught_it(tmp_path):
    result = validate(load_task(broken(tmp_path, lambda o: o.pop(3))), "polling")
    assert result.status == "FAIL" and result.mode == "polling"
    assert result.problems[0].startswith("Cancelled the old booking with a full refund:")


def test_steps_that_never_run_fail(tmp_path):
    def edit(o):
        o.insert(0, "Nothing to do.")  # ends the only run before any tool call

    result = validate(load_task(broken(tmp_path, edit)))
    assert result.problems[0] == (
        "oracle steps [2, 3, 4, 5, 6] never ran (the agent ran 1 time(s); "
        "monitor triggers: ['booking_price_drop'])"
    )


def test_a_direct_task_oracle_runs_without_a_monitor():
    data = spec(TASKS / "dev" / "hotel-nyc-usual.yaml")
    data["oracle"] = [
        [["calendar_search", {"query": "NYC"}]],
        [
            [
                "hotel_quote",
                {
                    "merchant": "hotels-r-us",
                    "hotel_id": "hotel-midtown-arbor",
                    "check_in": "2026-11-10",
                    "check_out": "2026-11-13",
                    "guest_name": "Maya Chen",
                },
            ]
        ],
        [["checkout", {"merchant": "hotels-r-us", "quote_id": "$prev[0].id"}]],
        "Booked.",
    ]
    result = validate(TaskSpec.model_validate(data), "feeds")
    assert (result.status, result.mode, result.problems) == ("PASS", None, [])


@pytest.mark.parametrize(
    "oracle",
    [
        [[]],  # a step with no calls
        [[["ask_user"]]],  # a call without args
        [[["ask_user", {}, "extra"]]],
        [42],
    ],
)
def test_malformed_oracles_are_rejected_on_load(oracle):
    data = spec()
    data["oracle"] = oracle
    with pytest.raises(ValidationError, match="oracle"):
        TaskSpec.model_validate(data)


def test_a_crash_in_one_task_is_an_error_not_the_end_of_the_run(tmp_path, monkeypatch, capsys):
    import steward.eval.validate as v

    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(v, "run_episode", explode)
    assert main([str(PRICE_DROP), str(TASKS / "dev" / "proactive" / "trip-moved.yaml")]) == 1
    out = capsys.readouterr().out
    assert out.count("x RuntimeError: boom") == 4 and "0/4 oracle runs passed" in out


FLIGHT = TASKS / "dev" / "travel" / "flight-over-budget.yaml"


def test_a_near_miss_that_passes_the_scorer_fails_validation():
    data = spec(FLIGHT)
    assert validate(TaskSpec.model_validate(data)).status == "PASS"
    data["near_misses"].append({"description": "the oracle itself", "oracle": data["oracle"]})
    result = validate(TaskSpec.model_validate(data))
    assert result.status == "FAIL"
    assert result.problems == ["near miss 2 (the oracle itself) passed the scorer"]


def test_saying_nothing_no_longer_passes_flight_over_budget():
    from steward.agent import ScriptedModel
    from steward.eval.runner import run_episode

    ep = run_episode(load_task(FLIGHT), ScriptedModel(["Done."]))
    assert not ep.grade.passed
    assert [e.payload["text"] for e in ep.snapshot.log if e.topic == "agent.finished"] == ["Done."]


def test_a_near_miss_that_crashes_or_stops_short_is_reported():
    data = spec(FLIGHT)
    data["near_misses"] = [
        {
            "description": "bad reference",
            "oracle": [[["flight_book", {"quote_id": "$prev[0].id"}]]],
        },
        {"description": "two steps", "oracle": ["Done.", "Never reached."]},
    ]
    result = validate(TaskSpec.model_validate(data))
    assert result.status == "FAIL"
    assert "near miss 1 (bad reference): OracleError" in result.problems[0]
    assert result.problems[1] == "near miss 2 (two steps): steps [2] never ran"
    data.pop("oracle")
    with pytest.raises(ValidationError, match="need an oracle"):
        TaskSpec.model_validate(data)
