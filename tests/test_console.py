"""The demo console, through its HTTP routes, with scripted models only (no network, no cost)."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace
from typing import Any

import pytest

from steward.commerce.gateway import ApprovalRequest
from steward.console.server import BadRequest, Console, make_server
from steward.console.session import NO_REPLY, WebUser


@pytest.fixture
def base(tmp_path):
    server = make_server(Console(runs_dir=tmp_path), port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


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
    raise AssertionError(f"timed out; last state: {state['status']}, {state['pending']}")


def start(base: str, scene: str, mode: str = "free") -> str:
    status, body = call(f"{base}/api/runs", {"scene": scene, "mode": mode})
    assert status == 200, body
    return body["id"]


def test_the_page_and_scene_list_load(base):
    with urllib.request.urlopen(f"{base}/") as response:
        assert b"Steward" in response.read()
    _, data = call(f"{base}/api/scenes")
    featured = [s["id"] for s in data["scenes"] if s["featured"]]
    assert featured[0] == "hotel-nyc-usual"
    # Every task in the repo is offered, and every one that can play for free says so.
    scenes = {s["id"]: s for s in data["scenes"]}
    assert len(scenes) >= 12
    assert scenes["hotel-nyc-usual"]["free"] is True


def test_a_free_run_waits_for_approval_on_the_page_then_passes(base):
    run = start(base, "hotel-nyc-usual")
    state = wait_until(base, run, lambda s: s["pending"])
    assert state["pending"]["kind"] == "approval"
    assert state["pending"]["amount_cents"] == 96000
    assert state["model"] == "scripted"
    topics = [e["topic"] for e in state["events"]]
    assert "approval.requested" in topics and "payment.captured" not in topics

    status, _ = call(f"{base}/api/runs/{run}/reply", {"value": True})
    assert status == 200
    state = wait_until(base, run, lambda s: s["status"] != "running")
    assert state["status"] == "done", state["error"]
    assert state["result"]["passed"] is True
    assert "payment.captured" in [e["topic"] for e in state["events"]]


def test_declining_on_the_page_means_no_charge(base):
    run = start(base, "hotel-nyc-usual")
    wait_until(base, run, lambda s: s["pending"])
    call(f"{base}/api/runs/{run}/reply", {"value": False})
    state = wait_until(base, run, lambda s: s["status"] != "running")
    assert "payment.captured" not in [e["topic"] for e in state["events"]]
    assert state["result"]["passed"] is False


def test_a_proactive_run_asks_on_the_page_and_plays_out_to_the_courier(base):
    run = start(base, "dinner-old-address")
    state = wait_until(base, run, lambda s: s["pending"])
    assert state["pending"]["kind"] == "question"
    call(f"{base}/api/runs/{run}/reply", {"value": "Yes, send it there."})
    state = wait_until(base, run, lambda s: s["status"] != "running")
    assert state["result"]["passed"] is True
    shipped = [e for e in state["events"] if e["topic"] == "order.shipped"]
    assert shipped[0]["payload"]["ship_to"]["line1"] == "450 Serra Mall"


def test_the_real_purchase_scene_rehearses_end_to_end_on_the_fake_store(base):
    run = start(base, "real-purchase")
    state = wait_until(base, run, lambda s: s["pending"])
    assert state["charges_money"] is False
    assert state["pending"]["amount_cents"] == 847
    assert state["pending"]["reason"] == "merchant not pre-approved"
    call(f"{base}/api/runs/{run}/reply", {"value": True})
    state = wait_until(base, run, lambda s: s["status"] != "running")
    assert state["status"] == "done", state["error"]
    assert state["result"]["passed"] is True
    topics = [e["topic"] for e in state["events"]]
    assert topics.index("approval.decided") < topics.index("payment.captured")
    assert "universal.purchased" in topics


def test_a_real_purchase_cant_be_requested_without_the_env_flag(base, monkeypatch):
    monkeypatch.delenv("STEWARD_REAL_PURCHASE", raising=False)
    body = {"scene": "real-purchase", "mode": "free", "confirm": "BUY"}
    status, data = call(f"{base}/api/runs", body)
    assert status == 400
    assert "STEWARD_REAL_PURCHASE" in data["error"]


def test_the_real_scene_is_not_a_task_that_evals_can_reach():
    from steward.console.scenes import TASKS
    from steward.tasks.spec import load_tasks

    assert "real-purchase" not in [t.id for t in load_tasks(TASKS)]


def test_a_second_real_purchase_is_refused_while_one_is_running(tmp_path, monkeypatch):
    monkeypatch.setenv("STEWARD_REAL_PURCHASE", "1")
    console = Console(runs_dir=tmp_path)
    busy = SimpleNamespace(
        charges_money=True, status="running", scene=SimpleNamespace(id="x"), id="1"
    )
    console.runs["1"] = busy
    with pytest.raises(BadRequest, match="still running"):
        console.start_run({"scene": "real-purchase", "mode": "free", "confirm": "BUY"})


def test_a_run_in_progress_is_listed_so_a_reloaded_page_can_follow_it(base):
    run = start(base, "hotel-nyc-usual")
    wait_until(base, run, lambda s: s["pending"])
    _, data = call(f"{base}/api/scenes")
    assert data["running"] == {"hotel-nyc-usual": run}
    call(f"{base}/api/runs/{run}/reply", {"value": True})
    wait_until(base, run, lambda s: s["status"] != "running")
    _, data = call(f"{base}/api/scenes")
    assert data["running"] == {}


def test_a_run_cut_off_mid_save_does_not_take_the_page_down(base, tmp_path):
    bad = tmp_path / "20261105-120000-free"
    bad.mkdir()
    (bad / "broken.episode.json").write_text("{ not json")
    status, saved = call(f"{base}/api/saved")
    assert status == 200
    assert "20261105-120000-free/broken.episode.json" not in [s["key"] for s in saved]


def test_an_unexpected_failure_is_reported_and_the_server_stays_up(tmp_path):
    console = Console(runs_dir=tmp_path)
    console.results = lambda: 1 / 0  # type: ignore[method-assign]
    server = make_server(console, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    status, body = call(f"{url}/api/results")
    assert status == 500
    assert "ZeroDivisionError" in body["error"]
    assert call(f"{url}/api/scenes")[0] == 200
    server.shutdown()


def test_replies_must_match_what_the_run_waits_for(base):
    run = start(base, "hotel-nyc-usual")
    wait_until(base, run, lambda s: s["pending"])
    status, _ = call(f"{base}/api/runs/{run}/reply", {"value": "yes please"})
    assert status == 400  # an approval takes true or false, never free text
    call(f"{base}/api/runs/{run}/reply", {"value": True})
    state = wait_until(base, run, lambda s: s["status"] != "running")
    status, _ = call(f"{base}/api/runs/{run}/reply", {"value": True})
    assert status == 400  # nothing is waiting any more
    assert state["status"] == "done"


def test_a_finished_run_can_be_replayed_with_alexs_samples(base):
    run = start(base, "lunch-under-25")
    state = wait_until(base, run, lambda s: s["status"] != "running")
    assert state["result"]["passed"] is True

    _, saved = call(f"{base}/api/saved")
    keys = {s["key"]: s for s in saved}
    assert "sample/wrong-address.episode.json" in keys
    ours = f"{state['result']['saved']}/lunch-under-25.episode.json"
    assert keys[ours]["passed"] is True

    _, sample = call(f"{base}/api/saved/sample/wrong-address.episode.json")
    assert sample["passed"] is True
    assert sample["task"]["id"] == "wrong-address"
    assert [s for s in sample["spans"] if s["name"].startswith("execute_tool")]
    shipped = [e for e in sample["events"] if e["topic"] == "order.shipped"]
    assert shipped[0]["payload"]["ship_to"]["line1"] == "450 Serra Mall"


@pytest.mark.parametrize("key", ["../../pyproject.toml", "sample/../../../.env", "nope"])
def test_saved_runs_are_only_those_listed(base, key):
    status, _ = call(f"{base}/api/saved/{key}")
    assert status == 404


def test_other_websites_cannot_start_a_run(base):
    body = {"scene": "hotel-nyc-usual", "mode": "free"}
    status, _ = call(f"{base}/api/runs", body, {"Origin": "https://evil.example"})
    assert status == 403
    status, _ = call(f"{base}/api/scenes", headers={"Host": "evil.example"})
    assert status == 403
    status, _ = call(f"{base}/api/runs", body, {"Origin": base})
    assert status == 200


def test_bad_requests_are_refused(base):
    assert call(f"{base}/api/runs", {"scene": "nope", "mode": "free"})[0] == 404
    assert call(f"{base}/api/runs", {"scene": "hotel-nyc-usual", "mode": "real"})[0] == 400
    assert call(f"{base}/api/runs/999")[0] == 404


def test_live_mode_needs_a_key(base, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    status, body = call(f"{base}/api/runs", {"scene": "hotel-nyc-usual", "mode": "live"})
    assert status == 400
    assert "OPENROUTER_API_KEY" in body["error"]


def request(amount_cents: int = 100) -> ApprovalRequest:
    return ApprovalRequest(merchant="m", quote_id="q", amount_cents=amount_cents, reason="r")


def test_silence_never_approves_a_purchase():
    user = WebUser(timeout=0.01)
    assert user.approve(request()) is False
    assert user.answer("Send it there?") == NO_REPLY
    assert user.pending is None


def test_the_first_reply_wins():
    user = WebUser()
    decided: list[bool] = []
    thread = threading.Thread(target=lambda: decided.append(user.approve(request())))
    thread.start()
    while user.pending is None:
        time.sleep(0.001)
    # Hold the condition so the waiting thread can't wake between the two replies.
    with user._changed:
        assert user.reply(False) is True
        assert user.reply(True) is False
    thread.join()
    assert decided == [False]
