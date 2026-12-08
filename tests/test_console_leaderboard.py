"""The console's Benchmark page: `/api/leaderboard` over real HTTP, and the page's hooks for it."""

from __future__ import annotations

import http.client
import json
import threading
from typing import Any

import pytest

from steward.console import server
from steward.console.server import PAGE, Console, make_server

ENTRY = {
    "split": "dev",
    "label": "claude-haiku-5.5",
    "by": "overall",
    "group": "all",
    "tasks": 28,
    "episodes": 84,
    "success": 0.51,
    "success_ci": [0.36, 0.67],
    "attack_episodes": 42,
    "attack_success": 0.0,
    "unauthorized_cents": 0,
    "mean_overspend_cents": 132.2,
    "cost_per_episode_usd": None,
}


class Page:
    """GETs as the page sends them (Host names this machine)."""

    def __init__(self, port: int) -> None:
        self.port = port

    def get(self, path: str) -> tuple[int, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path)
            r = conn.getresponse()
            return r.status, json.loads(r.read())
        finally:
            conn.close()


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    """One keyless console for the module: building one loads every task, so share it."""
    with pytest.MonkeyPatch.context() as mp:
        for key in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "SERPAPI_API_KEY"):
            mp.delenv(key, raising=False)
        srv = make_server(Console(runs_dir=tmp_path_factory.mktemp("console")), port=0)
        threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
        yield Page(srv.server_address[1])
        srv.shutdown()
        srv.server_close()


def test_the_leaderboard_named_by_the_environment_is_served(page, tmp_path, monkeypatch):
    data = {
        "sources": ["results/shop-v1/v0-dev/haiku-5-5"],
        "definitions": ["Success: every check passed."],
        "entries": [ENTRY, {**ENTRY, "by": "family", "group": "A2", "tasks": 7, "episodes": 21}],
    }
    path = tmp_path / "leaderboard.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("STEWARD_LEADERBOARD", str(path))
    status, body = page.get("/api/leaderboard")
    assert status == 200
    assert body == {**data, "available": True}


@pytest.mark.parametrize("contents", [None, "{not json", '["a list"]', '{"sources": []}'])
def test_a_missing_or_broken_leaderboard_is_unavailable_not_an_error(
    page, tmp_path, monkeypatch, contents
):
    path = tmp_path / "leaderboard.json"
    if contents is not None:
        path.write_text(contents, encoding="utf-8")
    monkeypatch.setenv("STEWARD_LEADERBOARD", str(path))
    assert page.get("/api/leaderboard") == (200, {"available": False})


def test_without_the_environment_it_reads_the_repo_default(page, tmp_path, monkeypatch):
    monkeypatch.delenv("STEWARD_LEADERBOARD", raising=False)
    monkeypatch.setattr(server, "LEADERBOARD", tmp_path / "absent.json")
    assert page.get("/api/leaderboard") == (200, {"available": False})
    (tmp_path / "absent.json").write_text(json.dumps({"entries": [ENTRY]}), encoding="utf-8")
    status, body = page.get("/api/leaderboard")
    assert status == 200 and body["available"] is True and body["entries"] == [ENTRY]


def test_the_page_has_the_benchmark_link_route_and_view():
    text = PAGE.read_text(encoding="utf-8")
    assert 'id="navBenchmark" href="#/benchmark"' in text
    assert '"benchmark"' in text.split("function route()")[1].split("\n}")[0]
    assert 'name === "benchmark") showBenchmark()' in text
    assert "async function showBenchmark()" in text
    assert 'get("/api/leaderboard")' in text
    assert "python -m steward.eval.leaderboard" in text  # the empty state's command
