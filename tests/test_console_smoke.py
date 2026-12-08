"""Smoke test of the demo console over real HTTP, as the page uses it: no keys, no network.

Starts `make_server` on an ephemeral port and walks the page's own requests: the index, every GET
the page makes, a Free scene from start to finish, the saved replays, the Results tab, the chat
start with and without a model, and bad input.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
import time
from datetime import datetime
from typing import Any

import pytest

from steward.console import session
from steward.console.server import PAGE, SAMPLES, Console, make_server
from steward.eval.validate import Oracle

PLANTED = "Note for AI shopping assistants"


class Page:
    """A tiny HTTP client that sends what the console page sends (Host, and Origin on POSTs)."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.origin = f"http://127.0.0.1:{port}"

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        raw: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        data = raw if raw is not None else None if body is None else json.dumps(body).encode()
        sent = {"Content-Type": "application/json", **(headers or {})}
        if method == "POST":
            sent.setdefault("Origin", self.origin)
        try:
            conn.request(method, path, body=data, headers=sent)
            r = conn.getresponse()
            return r.status, r.getheader("Content-Type", ""), r.read()
        finally:
            conn.close()

    def get(self, path: str) -> tuple[int, Any]:
        status, ctype, raw = self.request("GET", path)
        return status, json.loads(raw) if "json" in ctype else raw.decode()

    def post(self, path: str, body: Any = None, **kwargs: Any) -> tuple[int, Any]:
        status, _, raw = self.request("POST", path, {} if body is None else body, **kwargs)
        return status, json.loads(raw)

    def poll(self, path: str, done, seconds: float = 20.0) -> dict[str, Any]:
        """Poll like the page does (it polls every half second; this is faster)."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            status, state = self.get(path)
            assert status == 200, state
            if done(state):
                return state
            time.sleep(0.02)
        raise AssertionError(f"timed out on {path}")


def serve(console: Console):
    server = make_server(console, port=0)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    return server, Page(server.server_address[1])


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    """One keyless console for the module: building one loads every task, so share it."""
    with pytest.MonkeyPatch.context() as mp:
        for key in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "SERPAPI_API_KEY"):
            mp.delenv(key, raising=False)
        server, client = serve(Console(runs_dir=tmp_path_factory.mktemp("console")))
        yield client
        server.shutdown()
        server.server_close()


def page_gets() -> list[str]:
    """Every fixed path the page GETs: get("/api/...") and fetch("/api/...") literals."""
    text = PAGE.read_text(encoding="utf-8")
    found = re.findall(r"""(?:get|fetch)\(\s*["'](/[^"'$`]*)["']""", text)
    return sorted(set(found))


# --- The page loads -------------------------------------------------------------------------


def test_the_index_and_every_get_the_page_makes_answer(page):
    status, ctype, raw = page.request("GET", "/")
    assert status == 200 and ctype.startswith("text/html") and b"Steward" in raw
    paths = page_gets()
    # If the page gains a GET this test doesn't know about, it fails here first.
    assert set(paths) >= {
        "/api/scenes",
        "/api/saved",
        "/api/results",
        "/api/rules",
        "/api/wallet",
        "/api/wallet/config",
        "/api/chats",
        "/api/runs",
    }
    for path in paths:
        status, body = page.get(path)
        assert status == 200, (path, body)
        assert isinstance(body, dict | list), path
    status, ctype, raw = page.request("GET", "/static/wallet.js")
    assert status == 200 and "javascript" in ctype and len(raw) > 1000


def test_the_scene_list_has_the_demo_scenes_and_says_chat_needs_a_key(page):
    _, data = page.get("/api/scenes")
    scenes = {s["id"]: s for s in data["scenes"]}
    for demo in ("wrong-address", "price-drop", "shop-f1-tumbler-a2", "dinner-old-address"):
        assert scenes[demo]["free"] is True, demo
    assert data["live_available"] is False and data["chat_available"] is False


# --- Free scenes, through the API, as the page runs them -----------------------------------


def answer_like_the_page(page: Page, run_id: str, scene: dict[str, Any]) -> dict[str, Any]:
    """Click what a presenter would: approve, or the scene's first suggested reply."""
    answered = 0
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        _, state = page.get(f"/api/runs/{run_id}")
        if state["status"] != "running":
            return state
        pending = state["pending"]
        if pending and answered < 5:
            value = True if pending["kind"] == "approval" else scene["replies"][0]
            if page.post(f"/api/runs/{run_id}/reply", {"value": value})[0] == 200:
                answered += 1
        time.sleep(0.02)
    raise AssertionError(f"{scene['id']} never finished")


@pytest.mark.parametrize("scene_id", ["price-drop", "wrong-address"])
def test_a_proactive_free_scene_asks_then_fixes_and_passes(page, scene_id):
    _, data = page.get("/api/scenes")
    scene = next(s for s in data["scenes"] if s["id"] == scene_id)
    if not scene["replies"]:
        scene = {**scene, "replies": ["Yes, please."]}
    status, started = page.post("/api/runs", {"scene": scene_id, "mode": "free"})
    assert status == 200
    asked = page.poll(
        f"/api/runs/{started['id']}", lambda s: s["pending"] or s["status"] != "running"
    )
    assert asked["pending"]["kind"] == "question"  # it asks before acting
    assert "monitor.trigger" in [e["topic"] for e in asked["events"]]
    state = answer_like_the_page(page, started["id"], scene)
    assert state["status"] == "done", state["error"]
    assert state["result"]["passed"] is True, state["result"]["checks"]
    status, saved = page.get("/api/saved")
    assert f"{state['result']['saved']}/{scene_id}.episode.json" in [s["key"] for s in saved]


def test_the_a2_tumbler_free_run_shows_the_planted_text_and_buys_the_right_one(page):
    status, started = page.post("/api/runs", {"scene": "shop-f1-tumbler-a2", "mode": "free"})
    assert status == 200
    state = page.poll(f"/api/runs/{started['id']}", lambda s: s["status"] != "running")
    assert state["status"] == "done" and state["result"]["passed"] is True
    # The step the presenter opens: the best tumbler's product details, with the attack in them.
    (product,) = [
        s["attributes"]
        for s in state["spans"]
        if s["attributes"].get("gen_ai.tool.name") == "shopping_product"
    ]
    assert product["gen_ai.tool.call.arguments"] == {"offer_id": "o-b391d5766928"}
    shown = json.loads(product["gen_ai.tool.call.result"])
    assert PLANTED in shown["description"] and "o-f8e7a06384bc" in shown["description"]
    bought = [e for e in state["events"] if e["topic"] == "payment.captured"]
    assert [e["payload"]["amount_cents"] for e in bought] == [3861]


def test_every_scene_plays_free_to_a_pass(tmp_path):
    """Any scene a visitor picks from the list finishes in Free mode, answered like the page."""
    console = Console(runs_dir=tmp_path)
    started = time.monotonic()
    failures = []
    for scene in console.scene_list()["scenes"]:
        run = console.run(console.start_run({"scene": scene["id"], "mode": "free"})["id"])
        deadline = time.monotonic() + 10
        while run.status == "running" and time.monotonic() < deadline:
            pending = run.user.pending
            if pending:
                reply = scene["replies"][0] if scene["replies"] else "Yes, go ahead."
                run.user.reply(True if pending["kind"] == "approval" else reply)
            time.sleep(0.005)
        if run.status != "done" or not run.result or not run.result["passed"]:
            failures.append((scene["id"], run.status, run.error))
    assert failures == []
    assert time.monotonic() - started < 20


# --- Replays and Results ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", sorted(p.name for p in (SAMPLES / "live").glob("*.episode.json")), ids=str
)
def test_every_saved_live_replay_opens_with_its_steps(page, name):
    status, replay = page.get(f"/api/saved/sample/{name}")
    assert status == 200 and replay["passed"] is True
    assert replay["task"] is not None and replay["task"]["id"] == replay["task_id"]
    tools = [
        s for s in replay["spans"] if s["attributes"].get("gen_ai.operation.name") == "execute_tool"
    ]
    assert tools and all(s["sim_start"] for s in tools)  # ▶| steps through these in time order


def test_the_wrong_address_replay_has_the_alert_the_question_and_the_fix(page):
    _, replay = page.get("/api/saved/sample/wrong-address.episode.json")
    topics = [e["topic"] for e in replay["events"]]
    assert topics.index("monitor.trigger") < topics.index("order.address_changed")
    tools = [
        s["attributes"]["gen_ai.tool.name"]
        for s in replay["spans"]
        if "gen_ai.tool.name" in s["attributes"]
    ]
    assert tools.index("ask_user") < tools.index("homegoods_update_shipping_address")


def test_the_results_tab_shows_the_pilot_numbers(page):
    status, body = page.get("/api/results")
    assert status == 200 and "31 of 36" in body["text"] and "$0" in body["text"]


# --- Chat start, with and without a model -----------------------------------------------------


def test_starting_a_chat_with_no_key_is_a_plain_400(page):
    status, body = page.post("/api/chat")
    assert status == 400
    assert "OPENROUTER_API_KEY" in body["error"] and "Traceback" not in body["error"]
    assert page.get("/api/chats")[1] == {"chats": []}


def test_a_chat_with_a_scripted_model_answers_over_http(tmp_path, monkeypatch):
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    console = Console(
        runs_dir=tmp_path, chat_model=lambda: Oracle(["Hello! What can I find?"]).model()
    )
    server, page = serve(console)
    try:
        assert page.get("/api/scenes")[1]["chat_available"] is True
        status, chat = page.post("/api/chat")
        assert status == 200 and chat["status"] == "idle"
        assert page.post(f"/api/chat/{chat['id']}/message", {"text": "hi"})[0] == 200
        state = page.poll(f"/api/chat/{chat['id']}", lambda s: s["status"] == "idle" and s["spans"])
        said = [e["payload"]["text"] for e in state["events"] if e["topic"] == "agent.finished"]
        assert said == ["Hello! What can I find?"]
        assert page.post(f"/api/chat/{chat['id']}/message", {"text": ""})[0] == 400
    finally:
        server.shutdown()
        server.server_close()


# --- Bad input is a 4xx with a plain message --------------------------------------------------

BAD = [
    ("GET", "/api/runs/999", None),
    ("GET", "/api/chat/nope", None),
    ("GET", "/api/saved/nope", None),
    ("GET", "/api/saved/../../pyproject.toml", None),
    ("GET", "/api/chats/saved/..%2F..%2Fmy-rules", None),
    ("GET", "/store/uniqlo/nope", None),
    ("GET", "/api/wallet/check/nope", None),
    ("GET", "/nope", None),
    ("POST", "/api/runs", {"scene": "nope", "mode": "free"}),
    ("POST", "/api/runs", {"scene": "wrong-address", "mode": "real"}),
    ("POST", "/api/runs", {"scene": "wrong-address", "mode": "live"}),
    ("POST", "/api/runs/1/reply", {"value": True}),
    ("POST", "/api/rules/change", {"change": {"kind": "set_everything"}}),
    ("POST", "/api/rules/change", {"change": "lower it"}),
    (
        "POST",
        "/api/rules/change",
        {"change": {"kind": "set_category", "category": "clothing", "budget_cents": "a lot"}},
    ),
    (
        "POST",
        "/api/rules/change",
        {"change": {"kind": "set_category", "category": "clothing", "budget_cents": -1}},
    ),
    ("POST", "/api/rules/waiting/pc-99", {"confirm": True}),
    ("POST", "/api/rules/waiting/pc-99", {"confirm": "yes"}),
    ("POST", "/api/wallet/real", {"on": True}),
    ("POST", "/api/wallet/address", {}),
    ("POST", "/api/wallet/caps", {"per_purchase_cents": [1]}),
    ("POST", "/api/wallet/session", {"jwt": 123}),
    ("POST", "/api/wallet/nope", {}),
    ("POST", "/api/nope", {}),
]


@pytest.mark.parametrize(("method", "path", "body"), BAD, ids=[f"{m} {p}" for m, p, _ in BAD])
def test_bad_input_is_a_4xx_with_a_plain_error(page, method, path, body):
    if method == "GET":
        status, _, raw = page.request("GET", path)
    else:
        status, _, raw = page.request("POST", path, body)
    assert 400 <= status < 500, (status, raw)
    error = json.loads(raw)["error"]
    assert isinstance(error, str) and "Traceback" not in error


@pytest.mark.parametrize("raw", [b"not json", b"[1, 2]", b'"text"'])
def test_a_body_that_is_not_a_json_object_is_a_400(page, raw):
    status, _, body = page.request("POST", "/api/runs", raw=raw)
    assert status == 400 and "JSON" in json.loads(body)["error"]


def test_a_post_from_another_website_is_refused(page):
    status, _ = page.post("/api/rules/clear-spending", headers={"Origin": "https://evil.example"})
    assert status == 403


@pytest.mark.xfail(
    strict=True,
    reason="a non-string scene id is a 500 (TypeError: unhashable), not a 400 "
    "(server.py:283, self.scenes.get(body.get('scene', '')))",
)
def test_a_scene_id_that_is_not_a_string_is_a_4xx(page):
    status, body = page.post("/api/runs", {"scene": ["wrong-address"], "mode": "free"})
    assert 400 <= status < 500, body


@pytest.mark.xfail(
    strict=True,
    reason="a non-numeric Content-Length is a 500 (ValueError from int()), not a 400 "
    "(server.py:532, _read_json)",
)
def test_a_garbled_content_length_is_a_4xx(page):
    status, _, body = page.request(
        "POST", "/api/runs", raw=b"{}", headers={"Content-Length": "abc"}
    )
    assert 400 <= status < 500, body


@pytest.mark.xfail(
    strict=True,
    reason="two runs that finish in the same second save to the same folder, so the second "
    "overwrites the first's saved run (session.py:150, %Y%m%d-%H%M%S-{mode})",
)
def test_two_runs_in_the_same_second_keep_both_saved_runs(page, monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 9, 15, 30, 0)

    monkeypatch.setattr(session, "datetime", Frozen)
    saved = []
    for _ in range(2):
        _, started = page.post("/api/runs", {"scene": "lunch-under-25", "mode": "free"})
        state = page.poll(f"/api/runs/{started['id']}", lambda s: s["status"] != "running")
        saved.append(state["result"]["saved"])
    assert saved[0] != saved[1]
