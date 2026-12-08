"""The paid-run ledger and the daily cap: one line per call, refusal before calling, Pacific days."""

import json
import threading
from datetime import UTC, datetime, timedelta

import pytest

from steward.agent.model import ModelTurn
from steward.eval.budget import (
    CAP_VAR,
    BudgetedModel,
    BudgetExceeded,
    RunLedger,
    call_cost,
    daily_cap,
    ledger_at,
)
from steward.eval.metrics import Prices

PRICES = Prices(input=3.0, output=15.0)  # USD per million tokens
NOON = datetime(2026, 12, 8, 20, tzinfo=UTC)  # 12:00 in Pacific time


class CountingModel:
    """Answers every call with 100,000 tokens in and 10,000 out: $0.45 at PRICES."""

    name = "counting"

    def __init__(self, cost=None):
        self.calls = 0
        self.cost = cost

    def respond(self, system, messages, tools):
        self.calls += 1
        usage = {"input_tokens": 100_000, "output_tokens": 10_000}
        if self.cost is not None:
            usage["cost_usd"] = self.cost
        return ModelTurn([{"type": "text", "text": "ok"}], [], "ok", "end_turn", "resp-x", usage)


def lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_every_call_appends_one_line_with_time_model_usage_and_cost(tmp_path):
    ledger = RunLedger(tmp_path / "runs" / "paid-ledger.jsonl", clock=lambda: NOON)
    model = BudgetedModel(CountingModel(), ledger, prices=PRICES)
    assert model.respond("s", [], []).text == "ok" and model.name == "counting"
    model.respond("s", [], [])
    first, second = lines(ledger.path)
    assert first == {
        "time": NOON.isoformat(),
        "model": "counting",
        "response_model": "resp-x",
        "stop_reason": "end_turn",
        "usage": {
            "input_tokens": 100_000,
            "output_tokens": 10_000,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        },
        "cost_usd": pytest.approx(0.45),
        "cost_source": "prices",
    }
    assert second["cost_usd"] == pytest.approx(0.45)
    assert ledger.spent_today() == pytest.approx(0.90)


def test_a_provider_cost_wins_over_prices_and_unknown_costs_count_zero():
    assert call_cost({"cost_usd": 0.01, "input_tokens": 10**6}, PRICES) == (0.01, "provider")
    assert call_cost({"input_tokens": 10**6}, PRICES) == (3.0, "prices")
    assert call_cost({"input_tokens": 10**6}, None) == (None, None)


def test_at_the_cap_it_refuses_before_calling_the_model(tmp_path):
    ledger = RunLedger(tmp_path / "ledger.jsonl", clock=lambda: NOON)
    inner = CountingModel(cost=0.45)
    model = BudgetedModel(inner, ledger, cap_usd=0.90)
    model.respond("s", [], [])
    model.respond("s", [], [])  # spend is now exactly $0.90
    with pytest.raises(BudgetExceeded) as caught:
        model.respond("s", [], [])
    assert inner.calls == 2 and len(lines(ledger.path)) == 2
    assert str(caught.value).startswith("BudgetExceeded: $0.90 of the $0.90 daily cap")


def test_the_cap_counts_other_processes_and_earlier_runs_today(tmp_path):
    path = tmp_path / "ledger.jsonl"
    yesterday = (NOON - timedelta(days=1)).isoformat()
    earlier = [
        {"time": yesterday, "cost_usd": 100.0},  # another day: not counted
        {"time": NOON.isoformat(), "cost_usd": 0.75},
        {"time": NOON.isoformat(), "cost_usd": None},
    ]
    path.write_text("".join(json.dumps(e) + "\n" for e in earlier) + '{"time": "half a li')
    ledger = RunLedger(path, clock=lambda: NOON)
    assert ledger.spent_today() == pytest.approx(0.75)
    with open(path, "a") as f:  # the other writer finishes its line, then adds one
        f.write('ne"}\n' + json.dumps({"time": NOON.isoformat(), "cost_usd": 0.25}) + "\n")
    model = BudgetedModel(CountingModel(cost=0.01), ledger, cap_usd=1.0)
    with pytest.raises(BudgetExceeded):
        model.respond("s", [], [])


def test_the_day_starts_over_at_pacific_midnight(tmp_path):
    now = [datetime(2026, 12, 9, 7, 59, tzinfo=UTC)]  # 23:59 Pacific, Dec 8
    ledger = RunLedger(tmp_path / "ledger.jsonl", clock=lambda: now[0])
    model = BudgetedModel(CountingModel(cost=1.0), ledger, cap_usd=1.0)
    model.respond("s", [], [])
    with pytest.raises(BudgetExceeded):
        model.respond("s", [], [])
    now[0] += timedelta(minutes=2)  # 00:01 Pacific, Dec 9
    assert model.respond("s", [], []).text == "ok"


def test_threads_share_one_ledger_without_losing_lines(tmp_path):
    ledger = RunLedger(tmp_path / "ledger.jsonl")
    model = BudgetedModel(CountingModel(cost=0.001), ledger, cap_usd=100.0)
    threads = [
        threading.Thread(target=lambda: [model.respond("s", [], []) for _ in range(25)])
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(lines(ledger.path)) == 200
    assert ledger.spent_today() == pytest.approx(0.2)


def test_one_ledger_per_path_and_nothing_written_before_a_call(tmp_path):
    path = tmp_path / "x" / "ledger.jsonl"
    assert ledger_at(path) is ledger_at(path)
    assert ledger_at(path).spent_today() == 0 and not path.exists()


def test_the_cap_setting(monkeypatch):
    monkeypatch.delenv(CAP_VAR, raising=False)
    assert daily_cap() is None
    monkeypatch.setenv(CAP_VAR, "15")
    assert daily_cap() == 15.0
    for bad in ("lots", "-1"):
        monkeypatch.setenv(CAP_VAR, bad)
        with pytest.raises(ValueError, match=CAP_VAR):
            daily_cap()
