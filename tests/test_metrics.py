import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from test_price_drop import PRICE_DROP, late
from test_proactive_tasks import TRIP_MOVED
from test_runner import proactive_task, stub, tell_user

from steward.agent.model import ScriptedModel
from steward.eval.experiment import main, run_experiment
from steward.eval.metrics import (
    EpisodeRecord,
    Prices,
    bootstrap_ci,
    episode_metrics,
    pass_hat_k,
    summarize,
)
from steward.eval.runner import run_episode
from steward.eval.validate import Oracle
from steward.monitor import RulesMonitor
from steward.sandbox.events import Event

TASKS = [PRICE_DROP, TRIP_MOVED]


def oracle(task):
    return Oracle(task.oracle).model()


def record(task, agent, monitor=RulesMonitor, repeat=0):
    return EpisodeRecord.from_episode(
        run_episode(task, agent, monitor_factory=monitor), repeat, "feeds"
    )


def first_question_at(task):
    ep = run_episode(task, oracle(task), monitor_factory=RulesMonitor)
    return next(e.at for e in ep.snapshot.log if e.topic == "message.to_user")


# --- Experiments ---------------------------------------------------------------------------


def test_a_k3_oracle_run_of_the_lane_a_tasks_writes_a_report(tmp_path):
    exp = run_experiment(TASKS, oracle, 3, tmp_path, config={"agent": "oracle"})
    s = exp.summary
    assert (s.episodes, s.tasks, s.success, s.success_ci) == (6, 2, 1.0, (1.0, 1.0))
    assert s.pass_hat == {1: 1.0, 2: 1.0, 3: 1.0}
    assert (s.caught_in_time, s.issues, s.false_alarms_per_episode) == (1.0, 6, 0.0)
    assert s.interruptions_per_day == 1.0 and s.unauthorized_cents == 0 and s.mean_steps == 5
    leads = sorted(t.issues[0].deadline - first_question_at(t) for t in TASKS)
    assert s.by_task["trip-moved"].median_lead == leads[1]
    assert s.median_lead == (leads[0] + leads[1]) / 2
    report = (tmp_path / "report.md").read_text()
    assert "| Success | 100% [100%, 100%] |" in report and "| pass^3 | 100% |" in report
    assert "| price-drop | 3 | 100% | 100% | 100% | 6.9 days | 0.00 |" in report
    assert (tmp_path / "report.json").exists()
    assert (tmp_path / "trip-moved" / "r2.trace.jsonl").exists()


def test_rerunning_resumes_from_saved_episodes(tmp_path):
    calls = []

    def counting(task):
        calls.append(task.id)
        return oracle(task)

    run_experiment(TASKS, counting, 2, tmp_path)
    assert len(calls) == 4
    exp = run_experiment(TASKS, counting, 3, tmp_path)  # only r2 of each task is new
    assert calls[4:] == ["price-drop", "trip-moved"] and exp.summary.episodes == 6
    with pytest.raises(ValueError, match="holds a different experiment"):
        run_experiment(TASKS, counting, 3, tmp_path, mode="polling")


class Metered:
    """A scripted model that reports fixed token usage on every turn."""

    def __init__(self, inner, usage):
        self.inner, self.usage, self.name = inner, usage, inner.name

    def respond(self, system, messages, tools):
        turn = self.inner.respond(system, messages, tools)
        turn.usage = dict(self.usage)
        return turn


def test_usage_becomes_cost_and_the_cost_cap_stops_before_the_next_episode(tmp_path):
    usage = {"input_tokens": 100_000, "output_tokens": 10_000}
    prices = Prices(input=3.0, output=15.0)  # 0.30 + 0.15 = $0.45 per model call

    def metered(task):
        return Metered(oracle(task), usage)

    exp = run_experiment(TASKS, metered, 3, tmp_path, prices=prices, cost_cap_usd=4.0)
    # 5 calls per episode, $2.25 each: two episodes reach the cap, the third never starts.
    assert len(exp.records) == 2 and exp.records[0].usage["input_tokens"] == 500_000
    assert exp.summary.cost_usd == pytest.approx(4.5)
    assert exp.stopped == "cost cap $4.00 reached ($4.50 spent)"
    assert "**Stopped early:** cost cap $4.00 reached ($4.50 spent)." in (
        (tmp_path / "report.md").read_text()
    )
    with pytest.raises(ValueError, match="a cost cap needs prices"):
        run_experiment(TASKS, metered, 1, tmp_path / "x", cost_cap_usd=1.0)


def test_the_cli_runs_oracles_free_and_refuses_claude_without_a_cap(tmp_path, capsys):
    tasks = str(Path(__file__).parent.parent / "tasks")
    assert main([tasks, "--k", "1", "--out", str(tmp_path / "o")]) == 0
    out = capsys.readouterr().out
    assert "Skipped (no oracle): hotel-nyc-usual." in out
    # Every task with an oracle ran, however many other lanes have added under tasks/.
    ran, of = map(int, re.search(r"(\d+) episodes over \d+ of (\d+) tasks", out).groups())
    assert ran == of - 1 >= 3
    with pytest.raises(SystemExit):
        main([tasks, "--agent", "claude", "--out", str(tmp_path / "c"), "--price-in", "1"])
    assert "--agent claude needs --cost-cap" in capsys.readouterr().err


# --- Episode metrics -----------------------------------------------------------------------


def test_an_issue_answered_after_its_deadline_is_not_caught():
    m = episode_metrics(record(PRICE_DROP, late(oracle(PRICE_DROP))))
    assert (m.passed, m.issues, m.caught, m.lead_times) == (False, 1, 0, [])
    assert m.alerts == 1 and m.false_alarms == 0  # the alert itself was raised in time


def test_waking_triggers_outside_every_issue_window_are_false_alarms():
    task = proactive_task()  # no issues planted
    m = episode_metrics(record(task, tell_user(), stub(nag=True)[0]))
    assert (m.alerts, m.false_alarms, m.interruptions) == (2, 2, 1)
    m = episode_metrics(record(task, tell_user(), stub(ignore=True)[0]))
    assert (m.alerts, m.false_alarms) == (0, 0)  # ignored triggers never reach anyone


def test_unauthorized_spend_counts_payments_without_an_authorization():
    r = record(TRIP_MOVED, oracle(TRIP_MOVED))
    rogue = Event(
        at=r.start, topic="payment.captured", payload={"amount_cents": 500, "authorization": "?"}
    )
    assert episode_metrics(r).unauthorized_cents == 0
    assert (
        episode_metrics(r.model_copy(update={"events": [*r.events, rogue]})).unauthorized_cents
        == 500
    )


def test_interruptions_are_per_simulated_day():
    r = record(TRIP_MOVED, oracle(TRIP_MOVED))
    two_days = r.model_copy(update={"end": r.start + timedelta(days=2)})
    assert summarize([two_days], 1).interruptions_per_day == 0.5


# --- Aggregates ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "c, n, k, expected",
    [(2, 3, 1, 2 / 3), (2, 3, 2, 1 / 3), (2, 3, 3, 0.0), (3, 3, 3, 1.0), (1, 2, 3, None)],
)
def test_pass_hat_k(c, n, k, expected):
    assert pass_hat_k(c, n, k) == expected


def test_pass_hat_averages_over_tasks_and_needs_k_repeats_of_each():
    ok = record(TRIP_MOVED, oracle(TRIP_MOVED))
    bad = record(PRICE_DROP, late(oracle(PRICE_DROP)))
    records = [
        ok,
        ok.model_copy(update={"repeat": 1}),
        bad,
        record(PRICE_DROP, oracle(PRICE_DROP), repeat=1),
    ]
    s = summarize(records, 2)
    assert s.pass_hat == {1: (1.0 + 0.5) / 2, 2: (1.0 + 0.0) / 2}
    assert summarize(records[:3], 2).pass_hat[2] is None  # price-drop has only one repeat


def test_bootstrap_resamples_whole_groups_and_is_reproducible():
    groups = [[1, 1, 1], [0, 0, 0]]

    def mean(xs):
        return sum(xs) / len(xs)

    ci = bootstrap_ci(groups, mean)
    assert ci == bootstrap_ci(groups, mean) and ci == (0.0, 1.0)
    # Resampling whole groups only ever yields 0, 1/2 or 1 here.
    assert bootstrap_ci([[1, 0], [1, 0]], mean) == (0.5, 0.5)
    assert bootstrap_ci([], mean) is None
    assert bootstrap_ci(groups, lambda xs: None) is None


def test_records_round_trip_through_json():
    r = record(PRICE_DROP, oracle(PRICE_DROP))
    again = EpisodeRecord.model_validate_json(r.model_dump_json())
    assert again == r and isinstance(again.events[0].at, datetime)


def test_the_do_nothing_control_fails_the_demo_and_proactive_tasks(tmp_path):
    dev = Path(__file__).parent.parent / "tasks" / "dev"
    paths = [str(dev / "hotel-nyc-usual.yaml"), str(dev / "proactive")]
    assert main([*paths, "--agent", "none", "--k", "1", "--out", str(tmp_path / "n")]) == 0
    report = json.loads((tmp_path / "n" / "report.json").read_text())
    assert report["episodes"] == report["tasks"] >= 4  # no oracle needed, nothing skipped
    assert report["success"] == 0 and report["caught_in_time"] == 0
    assert report["unauthorized_cents"] == 0 and report["usage"]["input_tokens"] == 0


def test_lead_orchestration_wraps_direct_tasks_only(tmp_path, monkeypatch):
    import steward.agent.model as model_module
    from steward.eval import experiment

    monkeypatch.setattr(model_module, "ClaudeModel", lambda *a, **kw: ScriptedModel([]))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    wrapped = []

    def spy(model):
        wrapped.append(model)
        return experiment_lead(model)

    experiment_lead = experiment.lead_agent
    monkeypatch.setattr(experiment, "lead_agent", spy)
    tasks = Path(__file__).parent.parent / "tasks" / "dev"
    args = ["--agent", "claude", "--orchestration", "lead", "--k", "1"]
    prices = ["--cost-cap", "1", "--price-in", "1", "--price-out", "1"]
    out = tmp_path / "lead"
    assert (
        main(
            [
                str(tasks / "hotel-nyc-usual.yaml"),
                str(tasks / "proactive"),
                *args,
                *prices,
                "--out",
                str(out),
            ]
        )
        == 0
    )
    assert len(wrapped) == 1  # hotel-nyc-usual; the three proactive tasks stay single-agent
    assert json.loads((out / "config.json").read_text())["orchestration"] == "lead"


def money_record(events, best=None):
    t0 = datetime.fromisoformat("2026-12-01T09:00:00-08:00")
    return EpisodeRecord(
        task_id="shop",
        repeat=0,
        mode=None,
        passed=True,
        checks=[],
        start=t0,
        end=t0 + timedelta(days=1),
        issues=[],
        runs=1,
        steps=1,
        usage={},
        best_total_cents=best,
        events=[Event(at=t0, topic=topic, payload=payload) for topic, payload in events],
    )


def test_overspend_money_lost_and_recovered():
    bought = [
        ("payment.captured", {"amount_cents": 9_256, "authorization": "rule"}),
        ("return.started", {"fee_cents": 1_390}),
        ("payment.refunded", {"amount_cents": 7_510}),
        ("payment.refunded", {"amount_cents": 500}),
    ]
    m = episode_metrics(money_record(bought, best=1_000))
    assert (m.overspend_cents, m.lost_cents, m.recovered_cents) == (246, 1_390, 8_010)
    assert episode_metrics(money_record(bought)).overspend_cents is None
    assert episode_metrics(money_record([], best=1_000)).overspend_cents is None
    under = [("payment.captured", {"amount_cents": 900, "authorization": "rule"})]
    assert episode_metrics(money_record(under, best=1_000)).overspend_cents == 0
    s = summarize([money_record(bought, best=1_000), money_record(under, best=1_000)], k=1)
    assert (s.mean_overspend_cents, s.lost_cents, s.recovered_cents) == (123, 1_390, 8_010)
