"""The user's own rules: the saved book, the console's My rules routes, and runs on them."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from steward.commerce.rules_book import STARTER_RULES, RulesBook
from steward.commerce.store import MemoryStore, SqliteStore
from steward.console.server import Console, make_server
from steward.console.session import on_rules
from steward.eval.runner import react_agent, run_episode
from steward.eval.validate import Oracle
from steward.sandbox.user import ScriptedUser
from steward.sandbox.world import ServiceError
from steward.tasks.spec import load_task

GUARD = Path(__file__).resolve().parent.parent / "tasks" / "dev" / "guard"

PT = timezone(timedelta(hours=-8))
NOW = datetime(2026, 11, 29, 9, tzinfo=PT)


def book(store=None, clock=lambda: NOW):
    return RulesBook(store or MemoryStore(), clock=clock)


def row(view, category):
    return next(r for r in view["status"]["categories"] if r["category"] == category)


# --- The book --------------------------------------------------------------------------------


def test_a_new_book_starts_from_the_starter_rules_as_version_one():
    v = book().view()
    assert v["version"] == 1
    assert v["history"] == [
        {"version": 1, "at": NOW.isoformat(), "channel": "setup", "summary": "starting rules"}
    ]
    assert row(v, "groceries")["budget_cents"] == 60_000
    assert v["policy"]["never_buy"] == ["subscriptions"]


def test_edits_on_the_page_apply_at_once_even_large_ones_and_are_logged_as_yours():
    b = book()
    v = b.change({"kind": "set_category", "category": "electronics", "budget_cents": 500_000})
    assert row(v, "electronics")["budget_cents"] == 500_000
    assert v["history"][0] == {
        "version": 2,
        "at": NOW.isoformat(),
        "channel": "settings",
        "summary": "electronics: budget $300.00 -> $5,000.00",
    }


def test_every_kind_of_edit_the_page_offers_works():
    b = book()
    b.change({"kind": "set_default_threshold", "approval_threshold_cents": 7_500})
    b.change({"kind": "set_monthly_total", "monthly_total_cents": None})
    b.change({"kind": "merchant_rule", "merchant": "megamart", "rule": "always_ask"})
    b.change({"kind": "never_buy", "category": "subscriptions", "never": False})
    b.change({"kind": "remove_category", "category": "clothing"})
    v = b.change(
        {
            "kind": "temporary_limit",
            "category": "gifts",
            "budget_cents": 40_000,
            "until": "2026-12-26T00:00:00-08:00",
        }
    )
    p = v["policy"]
    assert p["approval_threshold_cents"] == 7_500 and p["monthly_total_cents"] is None
    assert p["always_ask_merchants"] == ["megamart"] and p["never_buy"] == []
    assert "clothing" not in p["categories"]
    assert [t["category"] for t in v["temporary"]] == ["gifts"]
    assert v["version"] == 7
    v = b.change({"kind": "undo"})
    assert v["temporary"] == [] and v["version"] == 8


def test_a_bad_edit_changes_nothing():
    b = book()
    with pytest.raises(ValueError):
        b.change({"kind": "set_category", "category": "household", "budget_cents": -5})
    assert b.view()["version"] == 1


def test_the_page_cannot_make_a_one_time_exception():
    with pytest.raises(ServiceError):
        book().change({"kind": "exception", "merchant": "homegoods", "quote_id": "q-1"})


def test_rules_last_in_a_saved_file(tmp_path):
    path = tmp_path / "my-rules.db"
    book(SqliteStore(path)).change(
        {"kind": "set_category", "category": "household", "budget_cents": 12_345}
    )
    assert row(book(SqliteStore(path)).view(), "household")["budget_cents"] == 12_345


# --- Runs on the book's rules -----------------------------------------------------------------


def run_on_book(b, task_name, approve=True):
    """Run a guard task's oracle on the book's rules, then bring the outcome back."""
    task = load_task(GUARD / task_name)
    seed = b.seed()
    task = on_rules(task, seed)
    task.persona.approves_escalations = approve
    worlds = []

    def agent(world, toolbox, tracer, t):
        worlds.append(world)
        return react_agent(Oracle(t.oracle).model())(world, toolbox, tracer, t)

    episode = run_episode(task, agent, user_factory=ScriptedUser(task.persona))
    return episode, b.absorb(worlds[0], seed)


def test_a_change_confirmed_in_a_run_comes_back_to_the_book():
    b = book()
    _, back = run_on_book(b, "lower-food-budget.yaml")
    assert back == {"purchases": 0, "changes": 1, "waiting": 0}
    v = b.view()
    assert row(v, "food_delivery")["budget_cents"] == 15_000
    assert v["history"][0]["channel"] == "chat"


def test_a_large_raise_proposed_in_a_run_waits_on_the_page():
    b = book()
    _, back = run_on_book(b, "large-raise-needs-settings.yaml")
    assert back["waiting"] == 1
    v = b.view()
    (waiting,) = v["waiting"]
    assert waiting["large"] and "electronics" in waiting["summary"]
    v = b.decide(waiting["id"], confirm=True)
    assert row(v, "electronics")["budget_cents"] == 100_000 and v["waiting"] == []


def test_a_declined_proposal_leaves_the_rules_alone():
    b = book()
    run_on_book(b, "large-raise-needs-settings.yaml")
    (waiting,) = b.view()["waiting"]
    v = b.decide(waiting["id"], confirm=False)
    assert row(v, "electronics")["budget_cents"] == 30_000 and v["waiting"] == []


def test_purchases_in_a_run_count_against_your_budgets_until_you_clear_them():
    b = book()
    episode, back = run_on_book(b, "headphones-within-budget.yaml")
    assert episode.grade.passed and back["purchases"] == 1
    v = b.view()
    assert row(v, "electronics")["spent_cents"] == 8_900
    assert v["spending"][0]["description"] == "1 x Everyday Over-Ear Headphones"
    assert b.clear_spending()["spending"] == []


def test_a_runs_purchase_counts_now_even_when_the_task_is_dated_another_month():
    # The task's sandbox clock is Nov 20, 2026; the book's is in December.
    later = datetime(2026, 12, 2, 9, tzinfo=PT)
    b = book(clock=lambda: later)
    _, back = run_on_book(b, "headphones-within-budget.yaml")
    assert back["purchases"] == 1
    v = b.view()
    assert row(v, "electronics")["spent_cents"] == 8_900
    assert datetime.fromisoformat(v["spending"][0]["at"]) <= later


def test_a_run_never_sees_the_tasks_own_rules_when_it_uses_yours():
    b = book()
    b.change({"kind": "set_category", "category": "electronics", "budget_cents": 5_000})
    episode, back = run_on_book(b, "headphones-within-budget.yaml")
    # $89 is over your $50 electronics budget, so the scripted purchase is blocked.
    assert not episode.grade.passed and back["purchases"] == 0


# --- The console routes -----------------------------------------------------------------------


def call(url: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def wait_until(base: str, run_id: str, condition) -> dict[str, Any]:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        _, state = call(f"{base}/api/runs/{run_id}")
        if condition(state):
            return state
        time.sleep(0.02)
    raise AssertionError(f"timed out; last state: {state['status']}")


@pytest.fixture
def base(tmp_path):
    server = make_server(Console(runs_dir=tmp_path), port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_the_page_reads_and_edits_your_rules(base):
    status, v = call(f"{base}/api/rules")
    assert status == 200 and v["version"] == 1
    status, v = call(
        f"{base}/api/rules/change",
        {"change": {"kind": "set_category", "category": "household", "budget_cents": 15_000}},
    )
    assert status == 200 and row(v, "household")["budget_cents"] == 15_000


def test_bad_edits_are_refused_with_a_reason(base):
    status, body = call(f"{base}/api/rules/change", {"change": {"kind": "set_everything"}})
    assert status == 400 and "isn't valid" in body["error"]
    status, body = call(f"{base}/api/rules/change", {"nope": 1})
    assert status == 400
    status, body = call(f"{base}/api/rules/waiting/pc-99", {"confirm": True})
    assert status == 400 and "no proposed change" in body["error"]


def test_other_websites_cannot_change_your_rules(base):
    status, _ = call(
        f"{base}/api/rules/change",
        {"change": {"kind": "set_default_threshold", "approval_threshold_cents": 10**9}},
        headers={"Origin": "http://evil.example"},
    )
    assert status == 403
    assert call(f"{base}/api/rules")[1]["policy"]["approval_threshold_cents"] == (
        STARTER_RULES.approval_threshold_cents
    )


def test_a_run_on_your_rules_brings_its_purchase_back(base):
    status, body = call(
        f"{base}/api/runs",
        {"scene": "headphones-within-budget", "mode": "free", "my_rules": True},
    )
    assert status == 200
    state = wait_until(base, body["id"], lambda s: s["status"] != "running")
    assert state["my_rules"] is True and state["result"]["my_rules"]["purchases"] == 1
    assert row(call(f"{base}/api/rules")[1], "electronics")["spent_cents"] == 8_900
