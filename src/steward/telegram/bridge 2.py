"""Steward in Telegram: one linked phone chat talks to one console chat, and taps its cards.

- **Linking.** `link_url()` gives a one-time link (`t.me/<bot>?start=<code>`, 30 minutes). The
  private chat that sends `/start <code>` is linked, and the link is saved under `runs/`, so a
  restart keeps it. Every other chat gets one line, "This Steward is private.", and nothing
  reaches the console from it.
- **Messages.** A text from the linked chat is a message in its console chat
  (`Console.chat_message`), with the page's rules: while an offer is open, a message answers it
  with Not now.
- **The watcher.** `tick()` reads the console chat's `state()` and relays what's new in its
  events: Steward's replies, each offer as a card with Buy and Not now, each rule change as a
  card with Confirm and Decline, and each card's outcome, edited into the card.
- **Buttons.** A button's data is `<action>:<id>:<mac>`, signed with a key derived from the
  token and bound to the console chat. It counts only from the linked chat, only for the open
  card, and only once. A real-money card (a Crossmint store) has no Buy button: the bank's check
  runs on the console page. Silence never approves; the console's own offer timeout applies.
- **Packages.** With a `PackageWatcher`, `/track <code> [carrier]`, `/packages` and `/untrack
  <code>` watch EasyPost trackers. The watcher thread reads them about once a minute and tells the
  linked chat when one goes out for delivery, is delivered, or has a problem. On a problem (a
  failure, a return to the sender, a carrier exception, a later estimate) it also asks Steward, in
  the console chat and labelled as sent by the watcher, what the user's options are. That message
  waits until the chat is idle (no turn running, no card open), so it never answers a card; like
  any message, it can at most lead to a card the user taps.
- **Receipts.** Each sandbox purchase in any console chat of this process (this chat's, or one on
  the console page) sends the linked chat one receipt: the item, the total, the store, the budget
  and what the rules said at the Buy click (`receipts.py`). Never for real money; once per order;
  `STEWARD_TELEGRAM_RECEIPTS=0` turns them off.
- **Bench.** `/bench` replies with the CommerceBench top five from the leaderboard (`bench.py`).

`start()` runs long polling and the watcher in daemon threads; tests call `handle_update()` and
`tick()` directly instead.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from steward.commerce.policy import dollars
from steward.console.scenes import ROOT
from steward.console.server import BadRequest, Console, NotFound
from steward.integrations.easypost import EasyPostError, valid_carrier, valid_code
from steward.integrations.tracking import (
    Change,
    PackageWatcher,
    alert_text,
    status_text,
    steward_question,
)
from steward.telegram.bench import BENCH_PATH, bench_text
from steward.telegram.bot import TelegramError, escape
from steward.telegram.receipts import Receipts, receipts_on

STATE_PATH = ROOT / "runs" / "telegram.json"
TRACKING_PATH = ROOT / "runs" / "tracking.json"
TRACK_SECONDS = 60.0  # how often the watched packages are read again
LINK_SECONDS = 30 * 60.0
TICK_SECONDS = 1.0
TYPING_EVERY = 4.5  # Telegram shows "typing" for about 5 seconds
MAX_BACKOFF = 30.0
MAX_REPLY = 3500  # before escaping, which can lengthen it

PRIVATE = "This Steward is private."
CLOSED = "That offer is closed."
STILL_WORKING = "Still working on your last message…"
SORRY = "Something went wrong; try again."
REAL_NOTE = "Real purchase: open the console to pay."
TRACKING_OFF = (
    "Package tracking is off. To turn it on, put an EasyPost test key (it starts with EZTK) in "
    "EASYPOST_TEST_API_KEY in .env and restart Steward."
)
TRACK_USAGE = (
    "Send /track and a tracking code, and the carrier if you know it: /track EZ3000000003 USPS"
)
ASK_LABEL = "[Sent for me by Steward's package watcher] "
HELP = (
    "Tell me what to buy, like “a black down jacket in M”. I'll send an offer with Buy and Not "
    "now; nothing is bought until you tap Buy. A message sent while an offer is open answers it "
    "with Not now.\n\n"
    "/new starts a fresh chat\n/rules shows your budgets\n"
    "/track <i>code</i> watches a package\n/packages lists the packages you're watching\n"
    "/untrack <i>code</i> stops watching one\n/bench shows the CommerceBench top five\n"
    "/stop unlinks this chat"
)
COMMANDS = [
    ("help", "What Steward can do here"),
    ("new", "Start a fresh chat"),
    ("rules", "Your budgets and what's spent"),
    ("track", "Watch a package: /track <code> [carrier]"),
    ("packages", "The packages you're watching"),
    ("untrack", "Stop watching a package: /untrack <code>"),
    ("bench", "CommerceBench: the top five models"),
    ("stop", "Unlink this chat"),
]
OFFER_OUTCOMES = {
    "bought": "Bought.",
    "declined": "Not now. Nothing was charged.",
    "no_answer": "No answer in time. Nothing was charged.",
    "not_bought": "Not bought.",
    "dry_run": "Stopped at the payment step (real money is off). Nothing was charged.",
    "unconfirmed": "The payment's outcome is unknown: check your card and the store's email.",
}


@dataclass
class _Card:
    """A card message in the linked chat, and the console card it stands for."""

    id: str
    message_id: int
    text: str
    tapped: str = ""  # the action taken from this chat, if any


class TelegramBridge:
    def __init__(
        self,
        console: Console,
        bot: Any,
        state_path: Path = STATE_PATH,
        allowed_chat_id: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] | None = None,
        packages: PackageWatcher | None = None,
        track_every: float = TRACK_SECONDS,
        receipts: bool | None = None,
        bench_path: Path = BENCH_PATH,
    ) -> None:
        self.console = console
        self.bot = bot
        self.packages = packages
        self.track_every = track_every
        self._track_at = float("-inf")  # the first tick reads the packages
        self._asks: deque[str] = deque()  # questions for Steward, waiting for an idle chat
        self.bench_path = bench_path
        # None reads STEWARD_TELEGRAM_RECEIPTS; chats already open are read from their end.
        on = receipts_on() if receipts is None else receipts
        self.receipts: Receipts | None = Receipts(console) if on else None
        self.state_path = state_path
        self.clock = clock
        self.log = log or (lambda line: print(f"telegram: {line}", file=sys.stderr))
        self._key = bot.secret(b"steward-telegram-buttons")
        # One lock for everything: updates and the watcher take turns.
        self._lock = threading.RLock()
        self._username = ""
        self._code: tuple[str, float] | None = None
        self._seen: deque[int] = deque(maxlen=1000)  # Telegram may deliver an update twice
        self.offset = 0
        self.chat_id: int | None = allowed_chat_id if allowed_chat_id is not None else self._load()
        self.console_chat: str | None = None
        self._reset_relay()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    # --- Running ------------------------------------------------------------------------------

    def start(self) -> None:
        """Drop any webhook (long polling needs none), list the commands, start both threads."""
        for call in (self.bot.delete_webhook, lambda: self.bot.set_my_commands(COMMANDS)):
            try:
                call()
            except TelegramError as e:
                self.log(str(e))
        self._stop.clear()
        self._threads = [
            threading.Thread(target=self._poll, name="telegram-poll", daemon=True),
            threading.Thread(target=self._watch, name="telegram-watch", daemon=True),
        ]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=1.0)  # a long poll in flight ends on its own; the thread is a daemon

    def _poll(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            if self.poll_once():
                backoff = 1.0
            else:
                self._stop.wait(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF)

    def poll_once(self) -> bool:
        """One long poll and its updates. False if Telegram couldn't be reached."""
        try:
            updates = self.bot.get_updates(self.offset)
        except TelegramError as e:
            hint = ": is another copy of the bridge running?" if e.status == 409 else ""
            self.log(f"{e}{hint}; retrying")
            return False
        except Exception as e:  # noqa: BLE001 - polling must keep going
            self.log(f"polling failed ({type(e).__name__}); retrying")
            return False
        for update in updates:
            self.handle_update(update)
        return True

    def _watch(self) -> None:
        while not self._stop.wait(TICK_SECONDS):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - the watcher must keep going
                self.log(f"watcher error ({type(e).__name__})")

    # --- Linking ------------------------------------------------------------------------------

    def link_url(self) -> str:
        """The one-time link; a fresh code if the last one was used or has expired."""
        with self._lock:
            if self._code is None or self._code[1] <= self.clock():
                self._code = (secrets.token_urlsafe(16), self.clock() + LINK_SECONDS)
            if not self._username:
                self._username = str(self.bot.get_me().get("username", ""))
            return f"https://t.me/{self._username}?start={self._code[0]}"

    def _use_code(self, code: str) -> bool:
        if self._code is None or not hmac.compare_digest(code.encode(), self._code[0].encode()):
            return False
        expired = self._code[1] <= self.clock()
        self._code = None  # used once, or gone once it's expired
        return not expired

    def _load(self) -> int | None:
        try:
            chat_id = json.loads(self.state_path.read_text(encoding="utf-8")).get("chat_id")
        except (OSError, ValueError, AttributeError):
            return None
        return chat_id if isinstance(chat_id, int) else None

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"chat_id": self.chat_id}), encoding="utf-8")
        tmp.replace(self.state_path)

    def _link(self, chat_id: int) -> None:
        old = self.chat_id
        if old is not None and old != chat_id:
            self._close_console_chat()
            self._asks.clear()
            self._say(old, "Steward is now linked to another chat.")
        self.chat_id = chat_id
        self._save()
        self.log("linked a chat")
        self._say(chat_id, f"Linked. This chat now talks to Steward.\n\n{HELP}")

    def _unlink(self) -> None:
        chat_id = self.chat_id
        self._close_console_chat()
        self._asks.clear()
        self.chat_id = None
        self._save()
        if chat_id is not None:
            self._say(chat_id, "Unlinked. This chat can't reach Steward any more.")
        try:
            self.log(f"unlinked; to link again, open {self.link_url()}")
        except TelegramError as e:
            self.log(f"unlinked; couldn't make a new link ({e})")

    # --- Updates from Telegram ----------------------------------------------------------------

    def handle_update(self, update: dict[str, Any]) -> None:
        """One update from getUpdates. Never raises."""
        with self._lock:
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                self.offset = max(self.offset, update_id + 1)
                if update_id in self._seen:
                    return
                self._seen.append(update_id)
            try:
                if isinstance(update.get("callback_query"), dict):
                    self._button(update["callback_query"])
                elif isinstance(update.get("message"), dict):
                    self._message(update["message"])
            except Exception as e:  # noqa: BLE001 - logged without the message's text
                self.log(f"update failed ({type(e).__name__})")
                where = update.get("message") or (update.get("callback_query") or {}).get("message")
                chat_id = ((where or {}).get("chat") or {}).get("id")
                if chat_id is not None and chat_id == self.chat_id:
                    self._say(chat_id, SORRY)

    def _message(self, message: dict[str, Any]) -> None:
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if not isinstance(chat_id, int):
            return
        text = str(message.get("text") or "").strip()
        command = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
        if chat_id != self.chat_id:
            code = text.split(maxsplit=1)[1].strip() if command == "/start" and " " in text else ""
            # Only a one-to-one chat can link: in a group, anyone there could tap Buy.
            if code and chat.get("type") == "private" and self._use_code(code):
                self._link(chat_id)
            else:
                self._say(chat_id, PRIVATE)
            return
        if command in ("/start", "/help"):
            self._say(chat_id, HELP)
        elif command == "/new":
            self._close_console_chat()
            self._open_console_chat()
            self._say(chat_id, "Started a new chat. What do you need?")
        elif command == "/rules":
            self._say(chat_id, self._rules_text())
        elif command == "/stop":
            self._unlink()
        elif command in ("/track", "/packages", "/untrack"):
            self._packages_command(chat_id, command, text.split()[1:])
        elif command == "/bench":
            self._say(chat_id, bench_text(self.bench_path))
        elif command:
            self._say(chat_id, HELP)
        elif not text:
            self._say(chat_id, "Send me a message in words.")
        else:
            self._to_steward(chat_id, text)

    def _to_steward(self, chat_id: int, text: str) -> None:
        if self.console_chat is None:
            self._open_console_chat()
        assert self.console_chat is not None
        try:
            self.console.chat_message(self.console_chat, {"text": text})
        except BadRequest:
            # The console refuses a message while a turn is running.
            self._say(chat_id, STILL_WORKING)
            return
        except NotFound:
            self.console_chat = None
            self._say(chat_id, SORRY)
            return
        self._typing(force=True)

    def _button(self, query: dict[str, Any]) -> None:
        query_id = str(query.get("id", ""))
        message = query.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        parts = str(query.get("data") or "").split(":")
        if (
            chat_id is None
            or chat_id != self.chat_id
            or self.console_chat is None
            or len(parts) != 3
            or parts[0] not in ("buy", "no", "ok", "dec")
            or not hmac.compare_digest(parts[2].encode(), self._mac(parts[0], parts[1]).encode())
        ):
            self._answer(query_id, CLOSED)
            return
        action, item = parts[0], parts[1]
        state = self.console.chat(self.console_chat).state()
        if action in ("buy", "no"):
            self._offer_button(query_id, action, item, state.get("offer"))
        else:
            self._change_button(query_id, action, item, state.get("pending"))

    def _offer_button(
        self, query_id: str, action: str, item: str, offer: dict[str, Any] | None
    ) -> None:
        card = self._offer_card
        if card is None or card.id != item or card.tapped or not offer or offer["id"] != item:
            self._answer(query_id, CLOSED)
            return
        if action == "buy" and offer.get("real") is not None:
            self._answer(query_id, REAL_NOTE)
            return
        assert self.console_chat is not None
        try:
            self.console.chat_offer(self.console_chat, item, {"buy": action == "buy"})
        except (BadRequest, NotFound):
            self._answer(query_id, CLOSED)
            return
        card.tapped = action
        self._answer(query_id, "Buying…" if action == "buy" else "Not now")
        self._edit(card, "Buying…" if action == "buy" else "Not now…")

    def _change_button(
        self, query_id: str, action: str, item: str, pending: dict[str, Any] | None
    ) -> None:
        card = self._change_card
        if card is None or card.id != item or card.tapped or not pending:
            self._answer(query_id, CLOSED)
            return
        assert self.console_chat is not None
        try:
            self.console.chat_reply(self.console_chat, {"value": action == "ok", "id": item})
        except (BadRequest, NotFound):
            self._answer(query_id, CLOSED)
            return
        card.tapped = action
        self._answer(query_id, "Confirmed" if action == "ok" else "Declined")
        self._edit(card, "Confirming…" if action == "ok" else "Declining…")

    # --- The console chat ---------------------------------------------------------------------

    def _reset_relay(self) -> None:
        self._cursor = 0
        self._offer_card: _Card | None = None
        self._change_card: _Card | None = None
        self._presented: dict[str, dict[str, Any]] = {}
        self._change_events: dict[str, str] = {}
        self._last_said = ""
        self._status = "idle"
        self._typing_at = float("-inf")

    def _open_console_chat(self) -> None:
        state = self.console.chat_start()
        self.console_chat = str(state["id"])
        self._reset_relay()
        self._cursor = len(state.get("events") or [])

    def _close_console_chat(self) -> None:
        """Leave the current console chat: decline whatever card it has open (silence never
        buys), and take the buttons off its cards here."""
        cid = self.console_chat
        if cid is None:
            return
        try:
            state = self.console.chat(cid).state()
            if state.get("offer"):
                self.console.chat_offer(cid, state["offer"]["id"], {"buy": False})
            if state.get("pending"):
                pending_id = state["pending"].get("quote_id")
                self.console.chat_reply(cid, {"value": False, "id": pending_id})
        except (BadRequest, NotFound):
            pass  # already closed
        for card in (self._offer_card, self._change_card):
            if card is not None:
                self._edit(card, "Closed.")
        self.console_chat = None
        self._reset_relay()

    def _rules_text(self) -> str:
        view = self.console.rules()
        rows = view.get("status", {}).get("categories", [])
        lines = ["<b>Your budgets</b>"]
        for row in rows:
            name = escape(str(row.get("category", "")))
            if row.get("budget_cents") is None:
                lines.append(f"{name}: no budget")
                continue
            period = f" {escape(str(row['period']))}" if row.get("period") else ""
            lines.append(
                f"{name}: {dollars(row.get('spent_cents', 0))} of "
                f"{dollars(row['budget_cents'])} spent{period}, "
                f"{dollars(row.get('remaining_cents', 0))} left"
            )
        if len(lines) == 1:
            lines.append("No budgets set.")
        if waiting := len(view.get("waiting") or []):
            lines.append(f"\n{waiting} rule change(s) waiting on the console's My rules page.")
        return "\n".join(lines)

    # --- Packages -----------------------------------------------------------------------------

    def _packages_command(self, chat_id: int, command: str, args: list[str]) -> None:
        if self.packages is None:
            self._say(chat_id, escape(TRACKING_OFF))
            return
        today = self.packages.today()
        if command == "/packages":
            watched = self.packages.packages()
            if not watched:
                self._say(chat_id, "You're not watching any packages. Send /track and a code.")
                return
            lines = ["<b>Packages you're watching</b>"]
            lines += [escape(status_text(s, today)) for s in watched]
            self._say(chat_id, "\n".join(lines))
            return
        if not args or not valid_code(args[0]) or (len(args) > 1 and not valid_carrier(args[1])):
            usage = TRACK_USAGE if command == "/track" else "Send /untrack and the tracking code."
            self._say(chat_id, escape(usage))
            return
        if command == "/untrack":
            gone = self.packages.remove(args[0])
            text = (
                f"Stopped watching your package ({gone.label})."
                if gone
                else f"You're not watching {args[0]}. /packages lists the ones you are."
            )
            self._say(chat_id, escape(text))
            return
        try:
            change = self.packages.add(args[0], args[1] if len(args) > 1 else None)
        except ValueError as e:
            self._say(chat_id, escape(f"Couldn't track that: {e}."))
            return
        except EasyPostError as e:
            self.log(str(e))
            why = (
                f"EasyPost answered HTTP {e.status}" if e.status else "EasyPost couldn't be reached"
            )
            self._say(chat_id, escape(f"Couldn't track that: {why}. Check the code and try again."))
            return
        s = change.shipment
        lines = [
            "Already watching it." if change.before else "Watching it. I'll tell you when it moves."
        ]
        lines.append(status_text(s, today))
        if s.last_message:
            where = f", {s.last_city.title()}" if s.last_city else ""
            lines.append(f"Last scan: {s.last_message}{where}.")
        if s.public_url:
            lines.append(s.public_url)
        if change.problem:
            lines.append(self._queue_ask(change))
        self._say(chat_id, escape("\n".join(lines)))

    def _poll_packages(self) -> list[Change]:
        if self.packages is None or self.chat_id is None or self.clock() < self._track_at:
            return []
        self._track_at = self.clock() + self.track_every
        try:
            return self.packages.poll_once()
        except Exception as e:  # noqa: BLE001 - the watcher must keep going
            self.log(f"package poll failed ({type(e).__name__})")
            return []

    def _package_alert(self, change: Change) -> None:
        if not change.kind or self.chat_id is None or self.packages is None:
            return
        text = alert_text(change, self.packages.today())
        if change.problem:
            text += " " + self._queue_ask(change)
        self._say(self.chat_id, escape(text))

    def _queue_ask(self, change: Change) -> str:
        """Queue the question for Steward about this problem; the line that tells the user."""
        assert self.packages is not None
        question = steward_question(change, self.packages.today())
        if question not in self._asks:
            self._asks.append(question)
        return "I'm asking Steward what your options are."

    def _ask_steward(self) -> None:
        """Send the oldest queued question to the console chat; called only when it's idle."""
        assert self.chat_id is not None
        question = self._asks[0]
        try:
            if self.console_chat is None:
                self._open_console_chat()
            assert self.console_chat is not None
            self.console.chat_message(self.console_chat, {"text": ASK_LABEL + question})
        except BadRequest:
            return  # busy after all; the next tick tries again
        except NotFound:
            self.console_chat = None
            return
        self._asks.popleft()
        self._say(self.chat_id, escape(f"I asked Steward for you: “{question}”"))
        self._typing(force=True)

    # --- The watcher --------------------------------------------------------------------------

    def tick(self) -> None:
        """Relay what's new in the linked chat's console chat; read the packages when due, tell
        the chat what changed, ask Steward about a problem once the chat is idle, and send a
        receipt for each new sandbox purchase in any console chat."""
        changes = self._poll_packages()  # outside the lock: it calls EasyPost
        with self._lock:
            if self.chat_id is None:
                self._new_receipts()  # read but not sent: an unlinked chat gets none later
                return
            for change in changes:
                self._package_alert(change)
            state = self._relay() if self.console_chat is not None else None
            idle = state is None or (
                state.get("status") not in ("working", "waiting")
                and not state.get("offer")
                and not state.get("pending")
            )
            if idle and self._asks:
                self._ask_steward()
            for text in self._new_receipts():  # after the relay, so a card's outcome comes first
                self._say(self.chat_id, text)

    def _new_receipts(self) -> list[str]:
        if self.receipts is None:
            return []
        try:
            return self.receipts.poll()
        except Exception as e:  # noqa: BLE001 - a receipt never stops the watcher
            self.log(f"receipts failed ({type(e).__name__})")
            return []

    def _relay(self) -> dict[str, Any] | None:
        """The console chat's state after relaying its news; None if the chat is gone."""
        assert self.chat_id is not None and self.console_chat is not None
        try:
            state = self.console.chat(self.console_chat).state()
        except NotFound:
            self.console_chat = None
            return None
        events = state.get("events") or []
        offer, pending, status = state.get("offer"), state.get("pending"), state.get("status")
        for event in events[self._cursor :]:
            self._event(event, offer)
        self._cursor = len(events)
        self._sync_offer(offer, status)
        self._sync_change(pending, status)
        if status == "working":
            self._typing()
        if status == "error" and self._status != "error":
            self._say(self.chat_id, SORRY)
        self._status = str(status)
        return state

    def _event(self, event: dict[str, Any], offer: dict[str, Any] | None) -> None:
        topic, payload = event.get("topic"), event.get("payload") or {}
        assert self.chat_id is not None
        if topic == "message.from_user":
            self._last_said = ""
        elif topic in ("message.to_user", "agent.finished"):
            text = str(payload.get("text") or "").strip()
            # A final reply that repeats a message just sent is sent once.
            if text and text != self._last_said:
                self._say(self.chat_id, escape(text[:MAX_REPLY]))
                self._last_said = text
        elif topic == "offer.presented":
            self._presented[str(payload.get("id"))] = payload
            if offer and offer["id"] == payload.get("id"):
                self._sync_offer(offer, "waiting")
        elif topic == "offer.decided":
            self._offer_decided(payload)
        elif topic == "policy.change_applied":
            self._change_events[str(payload.get("id"))] = "In effect now."
        elif topic == "policy.change_declined":
            self._change_events[str(payload.get("id"))] = "Declined. Nothing changed."

    def _sync_offer(self, offer: dict[str, Any] | None, status: Any) -> None:
        card = self._offer_card
        if offer and (card is None or card.id != offer["id"]):
            if card is not None:
                self._edit(card, "Closed.")
            self._show_offer(offer)
        elif not offer and card is not None and status in ("idle", "error"):
            # The turn ended without a decision this bridge saw; the card can't be answered now.
            self._edit(card, "Closed.")
            self._offer_card = None

    def _show_offer(self, offer: dict[str, Any]) -> None:
        assert self.chat_id is not None
        text = offer_text(offer)
        oid = str(offer["id"])
        not_now = {"text": "Not now", "callback_data": self._data("no", oid)}
        if offer.get("real") is not None:
            text += f"\n\n<i>{REAL_NOTE}</i>"
            if offer.get("real") is False:
                text += "\n<i>Real money is off, so it stops at the payment step.</i>"
            buttons = [[not_now]]
        else:
            buttons = [[{"text": "Buy", "callback_data": self._data("buy", oid)}, not_now]]
        message_id = self._say(self.chat_id, text, buttons)
        self._offer_card = _Card(oid, message_id, text)

    def _offer_decided(self, payload: dict[str, Any]) -> None:
        oid = str(payload.get("id"))
        outcome = OFFER_OUTCOMES.get(str(payload.get("outcome")), "Closed.")
        if payload.get("outcome") == "bought":
            order = f" Order {payload['order_id']}," if payload.get("order_id") else ""
            charged = payload.get("total_cents")
            outcome += order + (f" {dollars(charged)} charged." if charged is not None else "")
        elif payload.get("reason"):
            outcome += f" {payload['reason']}"
        card = self._offer_card
        if card is not None and card.id == oid:
            self._edit(card, outcome)
            self._offer_card = None
        elif oid in self._presented and self.chat_id is not None:
            # Opened and closed between two ticks (answered on the page): say what happened.
            self._say(
                self.chat_id, f"{offer_text(self._presented[oid])}\n\n<b>{escape(outcome)}</b>"
            )

    def _sync_change(self, pending: dict[str, Any] | None, status: Any) -> None:
        card = self._change_card
        if pending and pending.get("kind") == "approval":
            pid = str(pending.get("quote_id"))
            if card is None or card.id != pid:
                if card is not None:
                    self._edit(card, self._change_events.get(card.id, "Closed. Nothing changed."))
                self._show_change(pending)
            return
        if card is None:
            return
        outcome = self._change_events.get(card.id)
        if outcome is None and status not in ("idle", "error"):
            return  # the answer is still being applied
        if outcome is None:
            outcome = (
                "Not in effect yet: it's waiting on the console's My rules page."
                if card.tapped == "ok"
                else "Closed. Nothing changed."
            )
        self._edit(card, outcome)
        self._change_card = None

    def _show_change(self, pending: dict[str, Any]) -> None:
        assert self.chat_id is not None
        pid = str(pending.get("quote_id"))
        reason = str(pending.get("reason") or "").removeprefix("change your spending rules: ")
        lines = ["<b>Change your spending rules?</b>", escape(reason)]
        if pending.get("amount_cents"):
            lines.append(f"Raises your limits by {dollars(int(pending['amount_cents']))}.")
        text = "\n".join(lines)
        buttons = [
            [
                {"text": "Confirm", "callback_data": self._data("ok", pid)},
                {"text": "Decline", "callback_data": self._data("dec", pid)},
            ]
        ]
        self._change_card = _Card(pid, self._say(self.chat_id, text, buttons), text)

    # --- Sending ------------------------------------------------------------------------------

    def _mac(self, action: str, item: str) -> str:
        message = f"{self.console_chat}|{action}|{item}".encode()
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()[:16]

    def _data(self, action: str, item: str) -> str:
        return f"{action}:{item}:{self._mac(action, item)}"

    def _say(
        self, chat_id: int, text: str, buttons: list[list[dict[str, str]]] | None = None
    ) -> int:
        try:
            return int(self.bot.send_message(chat_id, text, buttons))
        except Exception as e:  # noqa: BLE001 - a failed message never stops the bridge
            self.log(f"send failed ({e if isinstance(e, TelegramError) else type(e).__name__})")
            return 0

    def _edit(self, card: _Card, outcome: str) -> None:
        """Show a card's outcome under it, without buttons."""
        if self.chat_id is None or not card.message_id:
            return
        try:
            self.bot.edit_message_text(
                self.chat_id, card.message_id, f"{card.text}\n\n<b>{escape(outcome)}</b>"
            )
        except Exception as e:  # noqa: BLE001 - only a stale button is left behind
            self.log(f"edit failed ({e if isinstance(e, TelegramError) else type(e).__name__})")

    def _answer(self, query_id: str, text: str) -> None:
        try:
            self.bot.answer_callback_query(query_id, text)
        except Exception as e:  # noqa: BLE001 - the button's spinner just times out
            self.log(f"answer failed ({e if isinstance(e, TelegramError) else type(e).__name__})")

    def _typing(self, force: bool = False) -> None:
        now = self.clock()
        if self.chat_id is None or (not force and now - self._typing_at < TYPING_EVERY):
            return
        self._typing_at = now
        try:
            self.bot.send_chat_action(self.chat_id, "typing")
        except Exception as e:  # noqa: BLE001 - cosmetic
            self.log(f"typing failed ({type(e).__name__})")


def offer_text(offer: dict[str, Any]) -> str:
    """An offer card's text, in Telegram HTML."""
    lines = [f"<b>{escape(str(offer.get('title') or 'Item'))}</b>"]
    store = " · ".join(str(x) for x in (offer.get("store"), offer.get("detail")) if x)
    if store:
        lines.append(escape(store))
    lines.append("")
    for line in offer.get("lines") or []:
        lines.append(
            f"{escape(str(line.get('description', '')))}: {dollars(int(line.get('amount_cents', 0)))}"
        )
    lines.append(f"<b>Total {dollars(int(offer.get('total_cents', 0)))}</b>")
    if offer.get("budget_left_cents") is not None and offer.get("budget_cents") is not None:
        category = str(offer.get("category") or "").capitalize()
        period = f" {offer['budget_period']}" if offer.get("budget_period") else ""
        lines.append(
            escape(
                f"{category} budget: {dollars(offer['budget_left_cents'])} left of "
                f"{dollars(offer['budget_cents'])}{period}"
            )
        )
    if offer.get("ship_to"):
        lines.append(escape(f"Ships to {offer['ship_to']}"))
    link = str(offer.get("link") or "")
    if link.startswith("https://"):
        lines.append(escape(link))
    if offer.get("why"):
        lines.append(f"<i>{escape(str(offer['why']))}</i>")
    return "\n".join(lines)
