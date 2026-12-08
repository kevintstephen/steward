"""The console's HTTP server: standard library only, and only ever on this machine.

Because a Live run spends credits, requests must name this machine as their host (so a website
can't reach the server by pointing its own domain here), and a POST from a browser must come from
this page.
"""

from __future__ import annotations

import html
import json
import os
import re
from collections.abc import Callable
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from pydantic import ValidationError

from steward.agent.model import Model
from steward.commerce.crossmint import CrossmintError, checked_id, next_step
from steward.commerce.policy import dollars
from steward.commerce.rules_book import RulesBook
from steward.commerce.store import SqliteStore
from steward.commerce.wallet import SESSION_FILE_NAME, Wallet
from steward.console.chat import ChatSession
from steward.console.scenes import ROOT, Scene, all_scenes
from steward.console.session import Run, task_summary
from steward.eval.claude import claude_model
from steward.sandbox.merchants.apparel import UNIQLO_SANDBOX, ApparelStore
from steward.sandbox.world import ServiceError
from steward.shopping.live.providers import search_from_env

HOST = "127.0.0.1"
PAGE = Path(__file__).with_name("index.html")
# Built from web/wallet.jsx (Crossmint's and Stytch's components); see web/README.md.
STATIC = {"wallet.js": Path(__file__).with_name("static") / "wallet.js"}
SAMPLES = ROOT / "docs" / "status" / "A-demo-samples"
# Built by `python -m steward.eval.leaderboard ... --out results/shop-v1`; STEWARD_LEADERBOARD wins.
LEADERBOARD = ROOT / "results" / "shop-v1" / "leaderboard.json"
MAX_BODY_BYTES = 64_000
SAVED_CHAT = re.compile(r"^[0-9]+(-[0-9]+)*$")
CHAT_LIST_LIMIT = 40


class _Server(ThreadingHTTPServer):
    # On Windows this flag lets a second server share the port silently, so a stale console
    # could answer instead of the one just started.
    allow_reuse_address = os.name != "nt"


class NotFound(Exception):
    pass


class BadRequest(Exception):
    pass


class Console:
    """What the routes do, separate from HTTP."""

    def __init__(
        self,
        runs_dir: Path = ROOT / "runs" / "console",
        chat_model: Callable[[], Model] | None = None,
        crossmint_client: Callable[[], Any] | None = None,
        crossmint_account: Any = None,
        search_client: Callable[[], Any] | None = None,
    ) -> None:
        self.runs_dir = runs_dir
        self.scenes = {scene.id: scene for scene in all_scenes()}
        self.runs: dict[str, Run] = {}
        self._ids = count(1)
        # The user's own rules, saved next to the console's runs (gitignored).
        self.book = RulesBook(SqliteStore(runs_dir / "my-rules.db"))
        # Chats need a model: Claude on your key, or one a test passes in.
        self.chat_model = chat_model
        self.chats: dict[str, ChatSession] = {}
        self._chat_ids = count(1)
        self.catalog = ApparelStore(UNIQLO_SANDBOX, name="uniqlo")  # for product pages
        # Your Crossmint sign-in, card and address, and the real-money switches. Tests and page
        # checks pass fakes for Crossmint's checkouts and account. The session JWT is also kept
        # under runs/console/ (gitignored) so a restart can restore it while it's still valid.
        self.wallet = Wallet(
            self.book, account=crossmint_account, session_file=runs_dir / SESSION_FILE_NAME
        )
        self.crossmint_client = crossmint_client
        # Real-store search (a provider's key, STEWARD_SEARCH_PROVIDER; shopping/live/providers.py):
        # only used where real-store checkouts are set up.
        cache = runs_dir.parent / "shopping-cache"
        self.search_client = search_client or (lambda: search_from_env(cache_dir=cache))
        self._card_checks: set[str] = set()  # approvals made by "Check my card", to withdraw

    # --- Chat ---------------------------------------------------------------------------------

    def chat_available(self) -> bool:
        return self.chat_model is not None or self.live_available()

    def chat_start(self) -> dict[str, Any]:
        if not self.chat_available():
            raise BadRequest(
                "Chat needs a model: start the console with uv run --env-file .env, with "
                "OPENROUTER_API_KEY set"
            )
        model = self.chat_model() if self.chat_model else claude_model()
        # Unique across restarts, so saved chats from earlier sessions stay in the list.
        chat_id = f"{datetime.now():%Y%m%d-%H%M%S}-{next(self._chat_ids)}"
        chat = ChatSession(
            chat_id,
            model,
            self.book,
            chats_dir=self.runs_dir / "chats",
            wallet=self.wallet,
            crossmint_client=self.crossmint_client() if self.crossmint_client else None,
            search_client=self.search_client(),
        )
        self.chats[chat_id] = chat
        return chat.state()

    def chat(self, chat_id: str) -> ChatSession:
        chat = self.chats.get(chat_id)
        if chat is None:
            raise NotFound(f"no chat {chat_id!r}")
        return chat

    def chat_message(self, chat_id: str, body: dict[str, Any]) -> dict[str, Any]:
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise BadRequest("send {text: '...'}")
        try:
            self.chat(chat_id).send(text[:2000])
        except ValueError as e:
            raise BadRequest(str(e)) from None
        return {"ok": True}

    def chat_offer(self, chat_id: str, offer_id: str, body: dict[str, Any]) -> dict[str, Any]:
        buy = body.get("buy")
        if not isinstance(buy, bool):
            raise BadRequest("send {buy: true} or {buy: false}")
        if not self.chat(chat_id).decide(offer_id, buy):
            raise BadRequest("that card isn't open any more")
        return {"ok": True}

    def chat_reply(self, chat_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if not self.chat(chat_id).reply(body.get("value"), body.get("id")):
            raise BadRequest("nothing is waiting for that answer")
        return {"ok": True}

    def chat_options(self, chat_id: str, proposal_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Select one tile on the compare card, or decline (option_id null / omitted)."""
        option_id = body.get("option_id")
        if option_id is not None and not isinstance(option_id, str):
            raise BadRequest("send {option_id: 'opt-1'} or {option_id: null}")
        if option_id is not None:
            option_id = option_id.strip() or None
        if not self.chat(chat_id).select_option(proposal_id, option_id):
            raise BadRequest("that compare card isn't open any more")
        return {"ok": True}

    def chat_authorize(self, chat_id: str, offer_id: str, again: bool = False) -> dict[str, Any]:
        """The Buy click on a real store's card: the payment approval, or its status after the
        bank's check on the page."""
        chat = self.chat(chat_id)
        return _crossmint_call(
            lambda: chat.approval_status(offer_id) if again else chat.authorize(offer_id)
        )

    def chat_list(self) -> dict[str, Any]:
        """Chats for the sidebar, newest first: this session's, then saved ones from before."""
        live = [
            {"id": c.id, "title": c.title(), "status": c.status, "live": True}
            for c in sorted(self.chats.values(), key=lambda c: c.id, reverse=True)
            if c.title()
        ]
        seen = {c.id for c in self.chats.values()}
        saved = []
        folder = self.runs_dir / "chats"
        files = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files[:CHAT_LIST_LIMIT]:
            if path.stem in seen or not SAVED_CHAT.match(path.stem):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # a chat cut off mid-save shouldn't take the list down
            title = data.get("title") or next(
                (
                    str(e.get("payload", {}).get("text", ""))
                    for e in data.get("events", [])
                    if e.get("topic") == "message.from_user"
                ),
                "",
            )
            if title:
                saved.append({"id": path.stem, "title": str(title)[:80], "live": False})
        return {"chats": live + saved}

    def saved_chat(self, chat_id: str) -> dict[str, Any]:
        if not SAVED_CHAT.match(chat_id):
            raise NotFound(f"no saved chat {chat_id!r}")
        path = self.runs_dir / "chats" / f"{chat_id}.json"
        if not path.is_file():
            raise NotFound(f"no saved chat {chat_id!r}")
        saved = json.loads(path.read_text(encoding="utf-8"))
        return {**saved, "id": chat_id, "status": "saved", "offer": None, "pending": None}

    def run_list(self) -> list[dict[str, Any]]:
        """This session's test runs, newest first."""
        return [
            {
                "id": r.id,
                "scene": r.scene.id,
                "title": r.scene.title,
                "mode": r.mode,
                "status": r.status,
                "passed": r.result.get("passed") if r.result else None,
                "saved": r.result.get("saved") if r.result else None,
            }
            for r in reversed(self.runs.values())
        ]

    # --- Wallet -------------------------------------------------------------------------------

    def wallet_view(self) -> dict[str, Any]:
        return self.wallet.view()

    def wallet_call(
        self, action: str, body: dict[str, Any], origin: str | None = None
    ) -> dict[str, Any]:
        w = self.wallet
        calls: dict[str, Callable[[], dict[str, Any]]] = {
            "session": lambda: w.set_session(body.get("jwt"), body.get("email", ""), origin),
            "signout": w.sign_out,
            "card": lambda: w.save_card(body.get("payment_method_id"), body.get("label", "")),
            "card-refresh": w.refresh_card,
            "remove-card": w.remove_card,
            "address": lambda: w.save_address(body),
            "real": lambda: w.set_real(_bool(body, "on")),
            "pause": lambda: w.set_paused(
                _bool(body, "paused"), "paused on the Wallet page" if body.get("paused") else ""
            ),
            "caps": lambda: w.set_caps(body.get("per_purchase_cents"), body.get("monthly_cents")),  # type: ignore[arg-type]
            "check": self._check_card,
        }
        call = calls.get(action)
        if call is None:
            raise NotFound(f"no wallet action {action!r}")
        return _crossmint_call(call)

    def _check_card(self) -> dict[str, Any]:
        intent = self.wallet.check_card()
        intent_id = checked_id(intent.get("orderIntentId"), "approval id")
        self._card_checks.add(intent_id)
        return {"id": intent_id, **_step_view(intent)}

    def card_check(self, intent_id: str, done: bool = False) -> dict[str, Any]:
        """The card check's approval after the bank's check; `done` withdraws it."""
        if intent_id not in self._card_checks:
            raise NotFound("no card check with that id")
        if done:
            self._card_checks.discard(intent_id)
            self.wallet.cancel_approval(intent_id)
            return {"ok": True}
        return _crossmint_call(
            lambda: {"id": intent_id, **_step_view(self.wallet.approval(intent_id))}
        )

    def wallet_config(self) -> dict[str, Any]:
        return {**self.wallet.public_config(), "bundle": STATIC["wallet.js"].is_file()}

    def product_page(self, store: str, sku: str) -> bytes:
        if store != self.catalog.name:
            raise NotFound(f"no store {store!r}")
        try:
            p = self.catalog.product(sku)
        except ServiceError:
            raise NotFound(f"no product {sku!r}") from None
        e = html.escape
        sold_out = ", ".join(f"{c} {s}" for c, s in p.sold_out) or "none"
        page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{e(p.name)}</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 16px;
color:#1b1f24;background:#f6f6f4}}.note{{background:#fbf1da;color:#8a5a00;padding:8px 12px;
border-radius:8px}}h1{{margin:.6em 0 .2em}}.price{{font-size:24px;font-weight:700}}</style></head>
<body><div class="note">{e(self.catalog.display_name)}: a simulated store. Nothing here is real.</div>
<h1>{e(p.name)}</h1><div class="price">{e(dollars(p.price_cents))}</div>
<p>{e(p.description)}</p><p><b>Colors:</b> {e(", ".join(p.colors))}<br>
<b>Sizes:</b> {e(", ".join(p.sizes))}<br><b>Sold out:</b> {e(sold_out)}</p></body></html>"""
        return page.encode()

    def live_available(self) -> bool:
        return bool(os.environ.get("OPENROUTER_API_KEY") or os.environ.get("ANTHROPIC_API_KEY"))

    def scene_list(self) -> dict[str, Any]:
        return {
            "scenes": [_scene_json(s) for s in self.scenes.values()],
            "live_available": self.live_available(),
            "running": {r.scene.id: r.id for r in self.runs.values() if r.status == "running"},
            "chat_available": self.chat_available(),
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
        book = self.book if body.get("my_rules") is True else None
        try:
            run = Run(str(next(self._ids)), scene, mode, self.runs_dir, book=book)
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

    # --- My rules ---------------------------------------------------------------------------

    def rules(self) -> dict[str, Any]:
        return self.book.view()

    def rules_change(self, body: dict[str, Any]) -> dict[str, Any]:
        change = body.get("change")
        if not isinstance(change, dict):
            raise BadRequest("send {change: {...}}")
        return self._rules_call(lambda: self.book.change(change))

    def rules_decide(self, change_id: str, body: dict[str, Any]) -> dict[str, Any]:
        confirm = body.get("confirm")
        if not isinstance(confirm, bool):
            raise BadRequest("send {confirm: true} or {confirm: false}")
        return self._rules_call(lambda: self.book.decide(change_id, confirm))

    def rules_clear_spending(self) -> dict[str, Any]:
        return self.book.clear_spending()

    @staticmethod
    def _rules_call(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        try:
            return call()
        except ValidationError as e:
            problems = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
            raise BadRequest(f"that change isn't valid: {problems}") from None
        except ServiceError as e:
            raise BadRequest(e.message) from None

    def results(self) -> dict[str, str]:
        return {"text": (SAMPLES / "pilot-results.txt").read_text(encoding="utf-8")}

    def leaderboard(self) -> dict[str, Any]:
        """The benchmark leaderboard's JSON plus `available`; `{"available": False}` if unreadable."""
        path = Path(os.environ.get("STEWARD_LEADERBOARD") or LEADERBOARD)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"available": False}
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            return {"available": False}
        return {**data, "available": True}


def _bool(body: dict[str, Any], name: str) -> bool:
    value = body.get(name)
    if not isinstance(value, bool):
        raise BadRequest(f"send {{{name}: true}} or {{{name}: false}}")
    return value


def _step_view(intent: dict[str, Any]) -> dict[str, Any]:
    step = next_step(intent)
    return {
        "status": step,
        "order_intent": intent if step == "verify" else None,
        "payment_method_id": intent.get("paymentMethodId") if step == "cvc" else None,
    }


def _crossmint_call(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run a wallet or approval call; what goes wrong is a 400 the page can show."""
    try:
        return call()
    except CrossmintError as e:
        raise BadRequest(f"{e.message}: {e.detail}" if e.detail else e.message) from None
    except ServiceError as e:
        raise BadRequest(e.message) from None
    except ValueError as e:
        raise BadRequest(str(e)) from None


def _scene_json(scene: Scene) -> dict[str, Any]:
    return {
        "id": scene.id,
        "title": scene.title,
        "owner": scene.owner,
        "blurb": scene.blurb,
        "replies": list(scene.replies),
        "featured": scene.featured,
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
            elif path == "/api/leaderboard":
                self._send_json(200, console.leaderboard())
            elif path == "/api/rules":
                self._send_json(200, console.rules())
            elif path == "/api/wallet":
                self._send_json(200, console.wallet_view())
            elif path == "/api/wallet/config":
                self._send_json(200, console.wallet_config())
            elif parts[:3] == ["api", "wallet", "check"] and len(parts) == 4:
                self._send_json(200, console.card_check(parts[3]))
            elif parts[:2] == ["static", "wallet.js"] and len(parts) == 2:
                if not STATIC["wallet.js"].is_file():
                    raise NotFound(path)
                self._send(200, STATIC["wallet.js"].read_bytes(), "text/javascript; charset=utf-8")
            elif path == "/api/chats":
                self._send_json(200, console.chat_list())
            elif parts[:3] == ["api", "chats", "saved"] and len(parts) == 4:
                self._send_json(200, console.saved_chat(parts[3]))
            elif path == "/api/runs":
                self._send_json(200, console.run_list())
            elif parts[:2] == ["api", "chat"] and len(parts) == 3:
                self._send_json(200, console.chat(parts[2]).state())
            elif (
                parts[:2] == ["api", "chat"]
                and len(parts) == 6
                and parts[3] == "offer"
                and parts[5] == "approval"
            ):
                self._send_json(200, console.chat_authorize(parts[2], parts[4], again=True))
            elif parts[0] == "store" and len(parts) == 3:
                self._send(
                    200, console.product_page(parts[1], parts[2]), "text/html; charset=utf-8"
                )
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
            elif parts == ["api", "chat"]:
                self._send_json(200, console.chat_start())
            elif parts[:2] == ["api", "chat"] and len(parts) == 4 and parts[3] == "message":
                self._send_json(200, console.chat_message(parts[2], body))
            elif parts[:2] == ["api", "chat"] and len(parts) == 4 and parts[3] == "reply":
                self._send_json(200, console.chat_reply(parts[2], body))
            elif parts[:2] == ["api", "chat"] and len(parts) == 5 and parts[3] == "options":
                self._send_json(200, console.chat_options(parts[2], parts[4], body))
            elif parts[:2] == ["api", "chat"] and len(parts) == 5 and parts[3] == "offer":
                self._send_json(200, console.chat_offer(parts[2], parts[4], body))
            elif (
                parts[:2] == ["api", "chat"]
                and len(parts) == 6
                and parts[3] == "offer"
                and parts[5] == "approval"
            ):
                self._send_json(200, console.chat_authorize(parts[2], parts[4]))
            elif parts[:3] == ["api", "wallet", "check"] and len(parts) == 5 and parts[4] == "done":
                self._send_json(200, console.card_check(parts[3], done=True))
            elif parts[:2] == ["api", "wallet"] and len(parts) == 3:
                self._send_json(200, console.wallet_call(parts[2], body, origin))
            elif parts == ["api", "rules", "change"]:
                self._send_json(200, console.rules_change(body))
            elif parts[:3] == ["api", "rules", "waiting"] and len(parts) == 4:
                self._send_json(200, console.rules_decide(parts[3], body))
            elif parts == ["api", "rules", "clear-spending"]:
                self._send_json(200, console.rules_clear_spending())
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

    return _Server((HOST, port), Handler)
