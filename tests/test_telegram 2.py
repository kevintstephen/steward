"""The Telegram bridge, with a fake bot and scripted models only (no network, no cost)."""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
import urllib.error
from datetime import date
from itertools import count
from typing import Any

import pytest

from steward.agent.model import ScriptedModel
from steward.console.chat import Offer
from steward.console.server import Console
from steward.eval.validate import Oracle
from steward.integrations.easypost import EasyPostError, Shipment
from steward.integrations.tracking import PackageWatcher
from steward.telegram.bot import Bot, TelegramError
from steward.telegram.bridge import (
    ASK_LABEL,
    CLOSED,
    HELP,
    PRIVATE,
    REAL_NOTE,
    SORRY,
    STILL_WORKING,
    TRACKING_OFF,
    TelegramBridge,
)

HOME = {"line1": "450 Serra Mall", "city": "Stanford", "state": "CA", "zip": "94305"}
QUOTE = [
    "apparel_quote",
    {"merchant": "uniqlo", "sku": "uld-jacket", "size": "M", "color": "Black", "ship_to": HOME},
]
OFFER = ["offer_purchase", {"merchant": "uniqlo", "quote_id": "q-1", "why": "Light and packable"}]
BUY_STEPS = [[QUOTE], [OFFER], "Done."]
JACKET_TOTAL = 6990 + 629 + 795
ALEX, STRANGER = 4242, 9999


class FakeBot:
    """Records every Bot API call; message ids count up from 100."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self.answers: list[tuple[str, str]] = []
        self.actions: list[int] = []
        self.calls: list[str] = []
        self.updates: list[Any] = []  # each get_updates pops one: a list, or an exception
        self._ids = count(100)

    def secret(self, purpose: bytes) -> bytes:
        return hashlib.sha256(b"fake-token" + purpose).digest()

    def get_me(self) -> dict[str, Any]:
        return {"username": "steward_test_bot"}

    def get_updates(self, offset: int, timeout: int = 25) -> list[dict[str, Any]]:
        self.calls.append(f"getUpdates {offset}")
        item = self.updates.pop(0) if self.updates else []
        if isinstance(item, Exception):
            raise item
        return item

    def send_message(self, chat_id: int, text: str, buttons=None) -> int:
        message_id = next(self._ids)
        self.sent.append({"chat": chat_id, "text": text, "buttons": buttons, "id": message_id})
        return message_id

    def edit_message_text(self, chat_id: int, message_id: int, text: str, buttons=None) -> None:
        self.edits.append({"chat": chat_id, "id": message_id, "text": text, "buttons": buttons})

    def answer_callback_query(self, callback_id: str, text: str = "") -> None:
        self.answers.append((callback_id, text))

    def send_chat_action(self, chat_id: int, action: str = "typing") -> None:
        self.actions.append(chat_id)

    def delete_webhook(self) -> None:
        self.calls.append("deleteWebhook")

    def set_my_commands(self, commands) -> None:
        self.calls.append("setMyCommands")

    def texts(self, chat_id: int = ALEX) -> list[str]:
        return [m["text"] for m in self.sent if m["chat"] == chat_id]

    def labels(self, message: dict[str, Any]) -> list[str]:
        return [b["text"] for row in message["buttons"] or [] for b in row]

    def button(self, message: dict[str, Any], label: str) -> str:
        return next(
            b["callback_data"] for row in message["buttons"] for b in row if b["text"] == label
        )


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


_updates = count(1)


def message(chat_id: int, text: str, kind: str = "private") -> dict[str, Any]:
    return {
        "update_id": next(_updates),
        "message": {"message_id": 1, "chat": {"id": chat_id, "type": kind}, "text": text},
    }


def tap(chat_id: int, data: str, message_id: int = 0) -> dict[str, Any]:
    return {
        "update_id": next(_updates),
        "callback_query": {
            "id": f"cb-{next(_updates)}",
            "data": data,
            "message": {"message_id": message_id, "chat": {"id": chat_id, "type": "private"}},
        },
    }


def make(tmp_path, steps=(), model=None, **kwargs):
    console = Console(
        runs_dir=tmp_path / "console",
        chat_model=model or (lambda: Oracle(list(steps)).model()),
    )
    bot = FakeBot()
    logs: list[str] = []
    kwargs.setdefault("state_path", tmp_path / "telegram.json")
    bridge = TelegramBridge(console, bot, log=logs.append, **kwargs)
    return bridge, bot, console


def linked(tmp_path, steps=(), **kwargs):
    bridge, bot, console = make(tmp_path, steps, **kwargs)
    code = bridge.link_url().split("start=")[1]
    bridge.handle_update(message(ALEX, f"/start {code}"))
    assert bridge.chat_id == ALEX
    return bridge, bot, console


def until(bridge, condition, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        bridge.tick()
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def card(bot, label: str) -> dict[str, Any]:
    return next(m for m in reversed(bot.sent) if label in bot.labels(m))


def spend(console) -> int:
    rows = console.rules()["status"]["categories"]
    return next(r for r in rows if r["category"] == "clothing")["spent_cents"]


# --- Linking ----------------------------------------------------------------------------------


def test_the_chat_that_sends_the_code_is_linked_and_saved(tmp_path):
    bridge, bot, _ = make(tmp_path)
    url = bridge.link_url()
    assert url.startswith("https://t.me/steward_test_bot?start=")
    bridge.handle_update(message(ALEX, f"/start {url.split('start=')[1]}"))
    assert bridge.chat_id == ALEX
    assert json.loads((tmp_path / "telegram.json").read_text()) == {"chat_id": ALEX}
    assert bot.texts()[0].startswith("Linked.")


def test_a_wrong_code_links_nothing(tmp_path):
    bridge, bot, _ = make(tmp_path)
    bridge.link_url()
    bridge.handle_update(message(ALEX, "/start not-the-code"))
    assert bridge.chat_id is None and bot.texts() == [PRIVATE]


def test_a_code_works_once(tmp_path):
    bridge, bot, _ = make(tmp_path)
    code = bridge.link_url().split("start=")[1]
    bridge.handle_update(message(ALEX, f"/start {code}"))
    bridge.handle_update(message(STRANGER, f"/start {code}"))
    assert bridge.chat_id == ALEX and bot.texts(STRANGER) == [PRIVATE]


def test_an_expired_code_links_nothing(tmp_path):
    clock = Clock()
    bridge, bot, _ = make(tmp_path, clock=clock)
    code = bridge.link_url().split("start=")[1]
    clock.now += 31 * 60
    bridge.handle_update(message(ALEX, f"/start {code}"))
    assert bridge.chat_id is None and bot.texts() == [PRIVATE]
    assert code not in bridge.link_url()  # a fresh code replaces it


def test_a_group_chat_cannot_link(tmp_path):
    bridge, bot, _ = make(tmp_path)
    code = bridge.link_url().split("start=")[1]
    bridge.handle_update(message(-100, f"/start {code}", kind="group"))
    assert bridge.chat_id is None and bot.texts(-100) == [PRIVATE]


def test_a_stranger_gets_one_line_and_no_console(tmp_path):
    bridge, bot, console = linked(tmp_path, ["Hi."])
    for text in ("Buy me a jacket", "/rules", "/new", "/stop", "/help"):
        bridge.handle_update(message(STRANGER, text))
    assert bot.texts(STRANGER) == [PRIVATE] * 5
    assert console.chats == {} and bridge.chat_id == ALEX


def test_the_link_survives_a_restart_and_stop_unlinks(tmp_path):
    _bridge, _bot, console = linked(tmp_path, ["Hi there."])
    again = TelegramBridge(console, FakeBot(), state_path=tmp_path / "telegram.json", log=print)
    assert again.chat_id == ALEX
    again.handle_update(message(ALEX, "hello"))
    until(again, lambda: "Hi there." in again.bot.texts())
    again.handle_update(message(ALEX, "/stop"))
    assert again.chat_id is None
    assert TelegramBridge(console, FakeBot(), state_path=tmp_path / "telegram.json").chat_id is None


def test_an_allowed_chat_id_prelinks(tmp_path):
    bridge, bot, _ = make(tmp_path, ["Hi."], allowed_chat_id=ALEX)
    bridge.handle_update(message(ALEX, "/help"))
    assert bot.texts()[0].startswith("Tell me what to buy")


# --- Messages ---------------------------------------------------------------------------------


def test_a_message_reaches_the_chat_and_the_reply_comes_back(tmp_path):
    bridge, bot, console = linked(tmp_path, ["Hi! What can I find for you?"])
    bridge.handle_update(message(ALEX, "hello"))
    until(bridge, lambda: "Hi! What can I find for you?" in bot.texts())
    (chat,) = console.chats.values()
    said = [e.payload["text"] for e in chat.world.bus.log if e.topic == "message.from_user"]
    assert said == ["hello"] and ALEX in bot.actions  # and it showed "typing"


def test_a_message_while_steward_works_says_still_working(tmp_path):
    gate = threading.Event()

    def slow(_prev):
        gate.wait(10)
        return "Done thinking."

    bridge, bot, _ = linked(tmp_path, model=lambda: ScriptedModel([slow]))
    bridge.handle_update(message(ALEX, "first"))
    bridge.handle_update(message(ALEX, "second"))
    assert STILL_WORKING in bot.texts()
    gate.set()
    until(bridge, lambda: "Done thinking." in bot.texts())


def test_a_console_failure_is_reported_and_the_bridge_carries_on(tmp_path, monkeypatch):
    bridge, bot, console = linked(tmp_path, ["Hi."])

    def broken(*_):
        raise RuntimeError("boom")

    monkeypatch.setattr(console, "chat_message", broken)
    bridge.handle_update(message(ALEX, "hello"))
    assert bot.texts()[-1] == SORRY
    monkeypatch.undo()
    bridge.handle_update(message(ALEX, "hello again"))
    until(bridge, lambda: "Hi." in bot.texts())


def test_rules_lists_budgets_and_spending(tmp_path):
    bridge, bot, _ = linked(tmp_path)
    bridge.handle_update(message(ALEX, "/rules"))
    assert "clothing: $0.00 of $200.00 spent" in bot.texts()[-1]


# --- Offer cards ------------------------------------------------------------------------------


def open_offer(tmp_path, steps=BUY_STEPS):
    bridge, bot, console = linked(tmp_path, steps)
    bridge.handle_update(message(ALEX, "Buy me a jacket"))
    until(bridge, lambda: any("Buy" in bot.labels(m) for m in bot.sent))
    chat = console.chat(bridge.console_chat)
    decided: list[tuple[str, bool]] = []
    real_decide = chat.decide

    def spy(offer_id, buy):
        decided.append((offer_id, buy))
        return real_decide(offer_id, buy)

    chat.decide = spy  # type: ignore[method-assign]
    return bridge, bot, console, chat, decided


def test_an_offer_comes_as_a_card_and_buy_buys_it(tmp_path):
    bridge, bot, console, _chat, decided = open_offer(tmp_path)
    offer = card(bot, "Buy")
    assert bot.labels(offer) == ["Buy", "Not now"]
    assert "Ultra Light Down Jacket" in offer["text"] and "Total $84.14" in offer["text"]
    assert "Clothing budget: $200.00 left of $200.00" in offer["text"]
    bridge.handle_update(tap(ALEX, bot.button(offer, "Buy"), offer["id"]))
    assert decided == [("offer-1", True)] and bot.answers[-1][1] == "Buying…"
    until(bridge, lambda: any("Bought." in e["text"] for e in bot.edits))
    final = bot.edits[-1]
    assert (
        final["id"] == offer["id"]
        and final["buttons"] is None
        and "$84.14 charged" in final["text"]
    )
    assert spend(console) == JACKET_TOTAL
    until(bridge, lambda: "Done." in bot.texts())


def test_not_now_declines_and_charges_nothing(tmp_path):
    bridge, bot, console, _chat, decided = open_offer(tmp_path)
    offer = card(bot, "Not now")
    bridge.handle_update(tap(ALEX, bot.button(offer, "Not now"), offer["id"]))
    assert decided == [("offer-1", False)]
    until(bridge, lambda: any("Nothing was charged" in e["text"] for e in bot.edits))
    assert spend(console) == 0


def test_a_button_counts_once(tmp_path):
    bridge, bot, console, chat, decided = open_offer(tmp_path)
    offer = card(bot, "Buy")
    bridge.handle_update(tap(ALEX, bot.button(offer, "Not now"), offer["id"]))
    bridge.handle_update(tap(ALEX, bot.button(offer, "Buy"), offer["id"]))
    assert decided == [("offer-1", False)] and bot.answers[-1][1] == CLOSED
    until(bridge, lambda: chat.status == "idle")
    bridge.handle_update(tap(ALEX, bot.button(offer, "Buy"), offer["id"]))  # stale: card closed
    assert decided == [("offer-1", False)] and bot.answers[-1][1] == CLOSED
    assert spend(console) == 0


def test_a_forged_button_is_refused(tmp_path):
    bridge, bot, _console, chat, decided = open_offer(tmp_path)
    for data in ("buy:offer-1:0000000000000000", "buy:offer-1", "buy:offer-1:x:y", ""):
        bridge.handle_update(tap(ALEX, data))
        assert bot.answers[-1][1] == CLOSED
    assert decided == [] and chat.offer is not None


def test_a_button_from_another_chat_is_refused(tmp_path):
    bridge, bot, _console, _chat, decided = open_offer(tmp_path)
    bridge.handle_update(tap(STRANGER, bot.button(card(bot, "Buy"), "Buy")))
    assert decided == [] and bot.answers[-1][1] == CLOSED


def test_a_button_from_before_new_is_refused_and_new_declines_the_open_card(tmp_path):
    bridge, bot, console, chat, decided = open_offer(tmp_path)
    old = card(bot, "Buy")
    bridge.handle_update(message(ALEX, "/new"))
    assert decided == [("offer-1", False)]
    assert any(e["id"] == old["id"] and "Closed." in e["text"] for e in bot.edits)
    bridge.handle_update(tap(ALEX, bot.button(old, "Buy"), old["id"]))
    assert bot.answers[-1][1] == CLOSED and decided == [("offer-1", False)]
    until(bridge, lambda: chat.status == "idle")
    assert spend(console) == 0


def real_offer(tmp_path, real: bool | None):
    bridge, bot, console = linked(tmp_path, ["Hi."])
    bridge.handle_update(message(ALEX, "/new"))
    chat = console.chat(bridge.console_chat)
    with chat._cv:  # a Crossmint card, as the chat would open it
        chat.offer = Offer(
            id="offer-1",
            merchant="crossmint",
            store="Allbirds",
            quote_id="run-1",
            title="Wool Runners, size 10",
            total_cents=11_000,
            lines=[{"description": "Wool Runners", "amount_cents": 11_000}],
            real=real,
        )
        chat.status = "waiting"
    bridge.tick()
    return bridge, bot, chat


def test_a_real_money_card_has_no_buy_button(tmp_path):
    bridge, bot, chat = real_offer(tmp_path, real=True)
    offer = card(bot, "Not now")
    assert bot.labels(offer) == ["Not now"] and REAL_NOTE in offer["text"]
    # Even a correctly signed Buy for it is refused: real money is paid on the page only.
    bridge.handle_update(tap(ALEX, bridge._data("buy", "offer-1"), offer["id"]))
    assert bot.answers[-1][1] == REAL_NOTE and chat._decision is None
    bridge.handle_update(tap(ALEX, bot.button(offer, "Not now"), offer["id"]))
    assert chat._decision == ("decline", "")


def test_a_real_store_card_with_real_money_off_has_no_buy_button_either(tmp_path):
    _, bot, _ = real_offer(tmp_path, real=False)
    offer = card(bot, "Not now")
    assert bot.labels(offer) == ["Not now"] and "Real money is off" in offer["text"]


# --- Rule-change cards ------------------------------------------------------------------------


def change_steps(budget):
    change = [
        "propose_policy_change",
        {"change": {"kind": "set_category", "category": "clothing", "budget_cents": budget}},
    ]
    return [[change], "Done."]


def test_a_rule_change_comes_as_a_card_and_confirm_applies_it(tmp_path):
    bridge, bot, console = linked(tmp_path, change_steps(15_000))
    bridge.handle_update(message(ALEX, "cap clothing at $150"))
    until(bridge, lambda: any("Confirm" in bot.labels(m) for m in bot.sent))
    change = card(bot, "Confirm")
    assert bot.labels(change) == ["Confirm", "Decline"]
    assert "clothing: budget $200.00 -&gt; $150.00" in change["text"]  # escaped HTML
    bridge.handle_update(tap(ALEX, bot.button(change, "Confirm"), change["id"]))
    until(bridge, lambda: any("In effect now." in e["text"] for e in bot.edits))
    assert console.rules()["policy"]["categories"]["clothing"]["budget_cents"] == 15_000
    bridge.handle_update(tap(ALEX, bot.button(change, "Confirm"), change["id"]))
    assert bot.answers[-1][1] == CLOSED


def test_decline_leaves_the_rules_alone(tmp_path):
    bridge, bot, console = linked(tmp_path, change_steps(15_000))
    bridge.handle_update(message(ALEX, "cap clothing at $150"))
    until(bridge, lambda: any("Decline" in bot.labels(m) for m in bot.sent))
    change = card(bot, "Decline")
    bridge.handle_update(tap(ALEX, bot.button(change, "Decline"), change["id"]))
    until(bridge, lambda: any("Nothing changed." in e["text"] for e in bot.edits))
    assert console.rules()["policy"]["categories"]["clothing"]["budget_cents"] == 20_000


# --- Polling and the bot client ---------------------------------------------------------------


def test_polling_survives_a_network_error_and_skips_repeats(tmp_path):
    bridge, bot, _ = make(tmp_path)
    repeat = message(STRANGER, "hi")
    bot.updates = [
        TelegramError("getUpdates", None, "network error (TimeoutError)"),
        [repeat, repeat],
    ]
    assert bridge.poll_once() is False
    assert bridge.poll_once() is True
    assert bot.texts(STRANGER) == [PRIVATE] and bridge.offset == repeat["update_id"] + 1
    bridge.poll_once()
    assert bot.calls[-1] == f"getUpdates {repeat['update_id'] + 1}"


TOKEN = "123456:SECRET-token-value"


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def test_the_token_never_appears_in_an_error(tmp_path):
    def http_error(request, timeout):
        body = io.BytesIO(json.dumps({"ok": False, "description": f"bad {TOKEN}"}).encode())
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, body)

    def network_error(request, timeout):
        raise urllib.error.URLError(OSError(f"can't reach {request.full_url}"))

    def not_ok(request, timeout):
        return Response(json.dumps({"ok": False, "echo": request.full_url}).encode())

    errors = []
    for opener in (http_error, network_error, not_ok):
        with pytest.raises(TelegramError) as e:
            Bot(TOKEN, urlopen=opener).send_message(1, "hi")
        errors.append(e.value)
    assert [str(e) for e in errors] == [
        "telegram sendMessage: HTTP 401",
        "telegram sendMessage: network error (OSError)",
        "telegram sendMessage: not ok",
    ]
    for e in errors:
        assert TOKEN not in f"{e} {e!r} {e.description} {e.__cause__} {e.args}"
    assert TOKEN not in repr(Bot(TOKEN))


def test_long_polling_waits_longer_on_the_socket_than_telegram_holds_the_call():
    seen = {}

    def opener(request, timeout):
        seen["timeout"], seen["body"] = timeout, json.loads(request.data)
        return Response(json.dumps({"ok": True, "result": [{"update_id": 7}]}).encode())

    assert Bot(TOKEN, urlopen=opener).get_updates(5) == [{"update_id": 7}]
    assert seen["body"]["timeout"] == 25 and seen["body"]["offset"] == 5 and seen["timeout"] > 25


def test_html_is_escaped_in_replies(tmp_path):
    bridge, bot, _ = linked(tmp_path, ["Use <b>this</b> & that"])
    bridge.handle_update(message(ALEX, "hi"))
    until(bridge, lambda: any("&lt;b&gt;" in t for t in bot.texts()))
    assert "Use &lt;b&gt;this&lt;/b&gt; &amp; that" in bot.texts()


# --- Packages ---------------------------------------------------------------------------------

TODAY = date(2026, 12, 9)


class FakeTrackers:
    """EasyPost's two tracker calls, from a dict of statuses by code; tests change them."""

    def __init__(self) -> None:
        self.status: dict[str, tuple[str, str, str]] = {}  # code -> (status, detail, estimate)
        self.calls: list[str] = []
        self.down = False

    def set(self, code: str, status: str, detail: str = "", est: str = "2026-12-09") -> None:
        self.status[code] = (status, detail or status, est)

    def _shipment(self, code: str) -> Shipment:
        status, detail, est = self.status.setdefault(code, ("pre_transit", "", ""))
        return Shipment(
            id=f"trk_{code.lower()}",
            code=code,
            carrier="USPS",
            status=status,
            status_detail=detail,
            est_delivery_date=est,
            last_message=status.replace("_", " ").capitalize(),
            last_city="STANFORD",
        )

    def create(self, tracking_code: str, carrier: str | None = None) -> Shipment:
        self.calls.append(f"create {tracking_code} {carrier}")
        if self.down:
            raise EasyPostError("trackers.create", 503)
        return self._shipment(tracking_code)

    def get(self, tracker_id: str) -> Shipment:
        self.calls.append(f"get {tracker_id}")
        return self._shipment(tracker_id.removeprefix("trk_").upper())


def tracked(tmp_path, steps=(), **kwargs):
    fake = FakeTrackers()
    clock = Clock()
    packages = PackageWatcher(fake, tmp_path / "tracking.json", today=lambda: TODAY)
    bridge, bot, console = linked(
        tmp_path, steps, packages=packages, clock=clock, track_every=60.0, **kwargs
    )
    return bridge, bot, console, fake, clock


def asked(console) -> list[str]:
    """What the watcher sent Steward (the chat logs a message once its turn starts)."""
    return [
        e.payload["text"]
        for chat in console.chats.values()
        for e in chat.world.bus.log
        if e.topic == "message.from_user" and e.payload["text"].startswith(ASK_LABEL)
    ]


def test_the_help_is_valid_telegram_html():
    # Telegram refuses a message with an unknown or unclosed tag, so only <i> may appear.
    assert "<code>" not in HELP and HELP.count("<i>") == HELP.count("</i>") == 2


def test_with_no_key_tracking_is_off_with_a_friendly_line(tmp_path):
    bridge, bot, console = linked(tmp_path)
    for text in ("/track EZ3000000003", "/packages", "/untrack EZ3000000003"):
        bridge.handle_update(message(ALEX, text))
    assert bot.texts()[-3:] == [TRACKING_OFF] * 3 and console.chats == {}


def test_track_replies_with_the_status_and_packages_and_untrack_list_and_stop(tmp_path):
    bridge, bot, _, fake, _ = tracked(tmp_path)
    fake.set("EZ2000000002", "in_transit", est="2026-12-10")
    bridge.handle_update(message(ALEX, "/track EZ2000000002"))
    assert fake.calls == ["create EZ2000000002 USPS"]
    assert bot.texts()[-1] == (
        "Watching it. I'll tell you when it moves.\n"
        "Your package (USPS …0002) is on its way, expected tomorrow.\n"
        "Last scan: In transit, Stanford."
    )
    bridge.handle_update(message(ALEX, "/track ez4000000004 usps"))
    assert fake.calls[-1] == "create EZ4000000004 USPS"
    bridge.handle_update(message(ALEX, "/packages"))
    assert bot.texts()[-1] == (
        "<b>Packages you're watching</b>\n"
        "Your package (USPS …0002) is on its way, expected tomorrow.\n"
        "Your package (USPS …0004) is waiting for the carrier to pick it up."
    )
    bridge.handle_update(message(ALEX, "/untrack EZ4000000004"))
    assert bot.texts()[-1] == "Stopped watching your package (USPS …0004)."
    bridge.handle_update(message(ALEX, "/untrack EZ4000000004"))
    assert bot.texts()[-1].startswith("You're not watching EZ4000000004.")
    bridge.handle_update(message(ALEX, "/untrack EZ2000000002"))
    bridge.handle_update(message(ALEX, "/packages"))
    assert bot.texts()[-1].startswith("You're not watching any packages.")


def test_bad_track_commands_get_the_usage_and_call_nothing(tmp_path):
    bridge, bot, _, fake, _ = tracked(tmp_path)
    for text in ("/track", "/track EZ3/../x", "/track EZ3000000003 US<b>PS", "/untrack"):
        bridge.handle_update(message(ALEX, text))
    assert fake.calls == []
    assert all(t.startswith("Send /") for t in bot.texts()[-4:])


def test_an_easypost_failure_says_so_without_secrets(tmp_path):
    bridge, bot, _, fake, _ = tracked(tmp_path)
    fake.down = True
    bridge.handle_update(message(ALEX, "/track EZ3000000003"))
    assert bot.texts()[-1] == (
        "Couldn't track that: EasyPost answered HTTP 503. Check the code and try again."
    )


def test_a_change_is_pushed_to_the_linked_chat_at_the_tracking_cadence(tmp_path):
    bridge, bot, _, fake, clock = tracked(tmp_path)
    fake.set("EZ2000000002", "in_transit")
    bridge.handle_update(message(ALEX, "/track EZ2000000002"))
    bridge.tick()  # the first tick reads the packages
    reads = len(fake.calls)
    fake.set("EZ2000000002", "out_for_delivery")
    clock.now += 30
    bridge.tick()
    assert len(fake.calls) == reads  # not due yet
    clock.now += 31
    bridge.tick()
    assert bot.texts()[-1] == "Your package (USPS …0002) is out for delivery, expected today."
    clock.now += 61
    bridge.tick()
    assert bot.texts()[-1] == "Your package (USPS …0002) is out for delivery, expected today."
    assert bot.texts().count(bot.texts()[-1]) == 1  # said once


def test_tracking_an_out_for_delivery_package_says_so_at_once(tmp_path):
    bridge, bot, console, fake, _ = tracked(tmp_path)
    fake.set("EZ3000000003", "out_for_delivery")
    bridge.handle_update(message(ALEX, "/track EZ3000000003"))
    assert "Your package (USPS …0003) is out for delivery, expected today." in bot.texts()[-1]
    bridge.tick()
    assert asked(console) == []  # good news: nothing to ask Steward


def test_a_failed_package_asks_steward_in_the_idle_chat_and_the_reply_comes_back(tmp_path):
    bridge, bot, console, fake, _ = tracked(tmp_path, ["You can ask USPS to redeliver it."])
    fake.set("EZ6000000006", "failure")
    bridge.handle_update(message(ALEX, "/track EZ6000000006"))
    assert bot.texts()[-1].endswith("I'm asking Steward what your options are.")
    bridge.tick()
    question = "My package EZ6000000006 from USPS couldn't be delivered. What are my options?"
    assert f"I asked Steward for you: “{question}”" in bot.texts()
    until(bridge, lambda: "You can ask USPS to redeliver it." in bot.texts())
    assert asked(console) == [ASK_LABEL + question]
    bridge.tick()
    assert len(asked(console)) == 1  # asked once


def test_a_delay_waits_while_steward_works_then_is_asked(tmp_path):
    gate = threading.Event()

    def slow(_prev):
        gate.wait(10)
        return "Found it."

    bridge, bot, console, fake, _ = tracked(
        tmp_path, model=lambda: ScriptedModel([slow, "You could ask for a refund."])
    )
    fake.set("EZ2000000002", "in_transit", est="2026-12-10")
    bridge.handle_update(message(ALEX, "/track EZ2000000002"))
    bridge.handle_update(message(ALEX, "find me socks"))  # Steward is now working
    fake.set("EZ2000000002", "in_transit", est="2026-12-12")
    bridge.tick()
    assert bot.texts()[-1] == (
        "Your package (USPS …0002) is delayed: now expected Sat Dec 12 (it was tomorrow). "
        "I'm asking Steward what your options are."
    )
    assert not any(t.startswith("I asked Steward") for t in bot.texts())  # queued: busy
    gate.set()
    until(bridge, lambda: "You could ask for a refund." in bot.texts())
    assert asked(console) == [
        ASK_LABEL + "My package EZ2000000002 from USPS is delayed (now expected Sat Dec 12). "
        "What are my options?"
    ]
    assert bot.texts().index("Found it.") < bot.texts().index("You could ask for a refund.")


def test_a_problem_never_answers_an_open_card(tmp_path):
    bridge, bot, console, fake, _ = tracked(tmp_path, ["Hi."])
    bridge.handle_update(message(ALEX, "/new"))
    chat = console.chat(bridge.console_chat)
    with chat._cv:  # an offer card is open, waiting for a tap
        chat.offer = Offer(
            id="offer-1",
            merchant="uniqlo",
            store="Uniqlo",
            quote_id="q-1",
            title="Ultra Light Down Jacket",
            total_cents=8414,
            lines=[{"description": "Jacket", "amount_cents": 8414}],
        )
        chat.status = "waiting"
    fake.set("EZ5000000005", "return_to_sender")
    bridge.handle_update(message(ALEX, "/track EZ5000000005"))
    for _ in range(3):
        bridge.tick()
    assert chat._decision is None and chat.offer is not None  # the card is untouched
    assert not any(t.startswith("I asked Steward") for t in bot.texts())
    with chat._cv:  # the user answers it on the page; the chat goes idle
        chat.offer, chat.status = None, "idle"
    until(bridge, lambda: asked(console) != [])
    assert asked(console) == [
        ASK_LABEL + "My package EZ5000000005 from USPS is being returned to the sender. "
        "What are my options?"
    ]


def test_a_stranger_cannot_use_the_package_commands(tmp_path):
    bridge, bot, console, fake, _ = tracked(tmp_path)
    for text in ("/track EZ3000000003", "/packages", "/untrack EZ3000000003"):
        bridge.handle_update(message(STRANGER, text))
    assert bot.texts(STRANGER) == [PRIVATE] * 3 and fake.calls == [] and console.chats == {}


def test_unlinked_means_no_polling(tmp_path):
    bridge, _, _, fake, _ = tracked(tmp_path)
    fake.set("EZ2000000002", "in_transit")
    bridge.handle_update(message(ALEX, "/track EZ2000000002"))
    bridge.handle_update(message(ALEX, "/stop"))
    fake.calls.clear()
    bridge.tick()
    assert fake.calls == []
