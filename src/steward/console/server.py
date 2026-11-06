"""The console's HTTP server: standard library only, and only ever on this machine.

Because a run can spend money, requests must name this machine as their host (so a website can't
reach the server by pointing its own domain here), and a POST from a browser must come from this
page.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import unquote

from steward.console.scenes import ROOT, Scene, all_scenes
from steward.console.session import Run, task_summary
from steward.console.universal_checkout import REAL_PURCHASE_ENV, real_purchases_enabled

HOST = "127.0.0.1"
PAGE = Path(__file__).with_name("index.html")
SAMPLES = ROOT / "docs" / "status" / "A-demo-samples"
MAX_BODY_BYTES = 64_000


class NotFound(Exception):
    pass


class BadRequest(Exception):
    pass


class Console:
    """What the routes do, separate from HTTP."""

    def __init__(self, runs_dir: Path = ROOT / "runs" / "console") -> None:
        self.runs_dir = runs_dir
        self.scenes = {scene.id: scene for scene in all_scenes()}
        self.runs: dict[str, Run] = {}
        self._ids = count(1)
        self._starting = Lock()

    def live_available(self) -> bool:
        return bool(os.environ.get("OPENROUTER_API_KEY") or os.environ.get("ANTHROPIC_API_KEY"))

    def scene_list(self) -> dict[str, Any]:
        return {
            "scenes": [_scene_json(s) for s in self.scenes.values()],
            "live_available": self.live_available(),
            "real_enabled": real_purchases_enabled(),
            "running": {r.scene.id: r.id for r in self.runs.values() if r.status == "running"},
        }

    def start_run(self, body: dict[str, Any]) -> dict[str, Any]:
        scene = self.scenes.get(body.get("scene", ""))
        if scene is None:
            raise NotFound(f"no scene {body.get('scene')!r}")
        mode = body.get("mode")
        if mode not in ("free", "live"):
            raise BadRequest("mode must be free or live")
        if mode == "live" and not self.live_available():
            raise BadRequest("Live needs OPENROUTER_API_KEY: start with uv run --env-file .env")
        confirmed_buy = body.get("confirm") == "BUY"
        if confirmed_buy and not real_purchases_enabled():
            raise BadRequest(f"A real purchase needs {REAL_PURCHASE_ENV}=1 in .env")
        with self._starting:  # so a double click can't start two purchases
            if confirmed_buy and any(
                r.charges_money and r.status == "running" for r in self.runs.values()
            ):
                raise BadRequest("A real purchase is still running. Wait for it to finish.")
            try:
                run = Run(str(next(self._ids)), scene, mode, self.runs_dir, confirmed_buy)
            except ValueError as e:
                raise BadRequest(str(e)) from None
            self.runs[run.id] = run
            run.start()
        return {"id": run.id}

    def run(self, run_id: str) -> Run:
        run = self.runs.get(run_id)
        if run is None:
            raise NotFound(f"no run {run_id!r}")
        return run

    def reply(self, run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if not self.run(run_id).user.reply(body.get("value")):
            raise BadRequest("that reply doesn't match what the run is waiting for")
        return {"ok": True}

    def saved_files(self) -> dict[str, Path]:
        """Every saved run, by the key the page asks for it with."""
        found = {f"sample/{p.name}": p for p in sorted((SAMPLES / "live").glob("*.episode.json"))}
        for p in sorted(self.runs_dir.glob("*/*.episode.json"), reverse=True):
            found[f"{p.parent.name}/{p.name}"] = p
        return found

    def saved_list(self) -> list[dict[str, Any]]:
        out = []
        for key, path in self.saved_files().items():
            try:
                episode = json.loads(path.read_text(encoding="utf-8"))
                out.append({"key": key, "task_id": episode["task_id"], "passed": episode["passed"]})
            except (ValueError, KeyError):  # a run cut off mid-save shouldn't take the page down
                continue
        return out

    def saved_run(self, key: str) -> dict[str, Any]:
        path = self.saved_files().get(key)
        if path is None:
            raise NotFound(f"no saved run {key!r}")
        episode = json.loads(path.read_text(encoding="utf-8"))
        trace = path.with_name(path.name.replace(".episode.json", ".trace.jsonl"))
        lines = trace.read_text(encoding="utf-8").splitlines()
        scene = self.scenes.get(episode["task_id"])
        return {
            **episode,
            "spans": [json.loads(line) for line in lines if line.strip()],
            "task": task_summary(scene.task()) if scene else None,
        }

    def results(self) -> dict[str, str]:
        return {"text": (SAMPLES / "pilot-results.txt").read_text(encoding="utf-8")}


def _scene_json(scene: Scene) -> dict[str, Any]:
    return {
        "id": scene.id,
        "title": scene.title,
        "owner": scene.owner,
        "blurb": scene.blurb,
        "replies": list(scene.replies),
        "featured": scene.featured,
        "real": scene.real,
        "free": scene.scripted_steps() is not None,
        "task": task_summary(scene.task()),
    }


def make_server(console: Console, port: int = 8329) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass  # a poll every half second would bury everything else in the terminal

        def do_GET(self) -> None:
            self._handle(self._get)

        def do_POST(self) -> None:
            self._handle(self._post)

        def _handle(self, route: Callable[[], None]) -> None:
            try:
                if self.headers.get("Host") not in self._allowed_hosts():
                    self._send_json(403, {"error": "this server only answers on localhost"})
                    return
                route()
            except NotFound as e:
                self._send_json(404, {"error": str(e)})
            except BadRequest as e:
                self._send_json(400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001 - shown on the page; the server must stay up
                self._send_json(500, {"error": f"{type(e).__name__}: {e}"})

        def _get(self) -> None:
            path = self.path.split("?")[0]
            parts = path.strip("/").split("/")
            if path == "/":
                self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/scenes":
                self._send_json(200, console.scene_list())
            elif path == "/api/saved":
                self._send_json(200, console.saved_list())
            elif path == "/api/results":
                self._send_json(200, console.results())
            elif parts[:2] == ["api", "saved"] and len(parts) >= 3:
                self._send_json(200, console.saved_run(unquote("/".join(parts[2:]))))
            elif parts[:2] == ["api", "runs"] and len(parts) == 3:
                self._send_json(200, console.run(parts[2]).state())
            else:
                raise NotFound(path)

        def _post(self) -> None:
            # Browsers send Origin on every POST; other local programs may leave it out.
            origin = self.headers.get("Origin")
            if origin is not None and origin.removeprefix("http://") not in self._allowed_hosts():
                self._send_json(403, {"error": "POSTs must come from the console page"})
                return
            parts = self.path.strip("/").split("/")
            body = self._read_json()
            if parts == ["api", "runs"]:
                self._send_json(200, console.start_run(body))
            elif parts[:2] == ["api", "runs"] and len(parts) == 4 and parts[3] == "reply":
                self._send_json(200, console.reply(parts[2], body))
            else:
                raise NotFound(self.path)

        def _allowed_hosts(self) -> set[str]:
            port = self.server.server_address[1]
            return {f"127.0.0.1:{port}", f"localhost:{port}"}

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                raise BadRequest("request too large")
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                raise BadRequest("request body must be JSON") from None
            if not isinstance(body, dict):
                raise BadRequest("request body must be a JSON object")
            return body

        def _send_json(self, status: int, data: Any) -> None:
            self._send(status, json.dumps(data).encode(), "application/json")

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer((HOST, port), Handler)
