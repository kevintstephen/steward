"""The Telegram bridge, with a fake bot and scripted models only (no network, no cost)."""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
import urllib.error
from itertools import count
from typing import Any

import pytest

from steward.agent.model import ScriptedModel
from steward.console.chat import Offer
from steward.console.server import Console
from steward.eval.validate import Oracle
from steward.telegram.bot import Bot, TelegramError
from steward.telegram.bridge import CLOSED, PRIVATE, REAL_NOTE, SORRY, STILL_WORKING, TelegramBridge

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
