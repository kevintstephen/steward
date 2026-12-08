"""Demo Day workflows end to end, headless: chats and the console driven by scripted models.

Each test is one path a visitor could see at the table, as the page would drive it. Paths that
`test_chat.py`, `test_wallet.py` and `test_shopping_live.py` already pin are not repeated here;
see `docs/status/A-manual-tests.md` for which test covers which path. No network, no model calls.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import pytest
from pydantic import BaseModel
from test_chat import (
    BUY_STEPS,
    HOME,
    JACKET_TOTAL,
    NOW,
    OFFER,
    QUOTE,
    chat_with,
    payments,
    tool_result,
    wait,
)
from test_shopping_live import STEPS as SEARCH_STEPS
from test_shopping_live import pages, search_client
from test_shopping_search import FakeSerpApi
from test_wallet import ADDRESS, START, token
from test_wallet import STEPS as REAL_STEPS
from test_wallet import wallet as real_wallet

from steward.commerce.crossmint import CrossmintError, FakeCrossmint, FakeCrossmintAccount
from steward.commerce.rules_book import RulesBook
from steward.commerce.store import MemoryStore
from steward.console.chat import ChatSession
from steward.console.server import Console, make_server
from steward.eval.validate import Oracle
from steward.shopping.live.search import SerpApiSearch
from steward.tools.base import Tool


def clothing(book: RulesBook) -> dict[str, Any]:
    return next(r for r in book.view()["status"]["categories"] if r["category"] == "clothing")


def offer_events(chat: ChatSession, topic: str) -> list[dict[str, Any]]:
    return [e.payload for e in chat.world.bus.log if e.topic == topic]


# --- Search, offer, Buy ---------------------------------------------------------------------


def test_search_then_offer_then_buy_records_the_order_and_the_budget():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    search = ["apparel_search", {"merchant": "uniqlo", "query": "down jacket"}]
    chat = chat_with([[search], [QUOTE], [OFFER], "Bought it."], book)
    chat.send("A light down jacket, size M, black")
    wait(lambda: chat.offer is not None)
    (searched,) = [
        s for s in chat.tracer.spans if s.attributes.get("gen_ai.tool.name") == "apparel_search"
    ]
    found = json.loads(searched.attributes["gen_ai.tool.call.result"])
    assert any(p["sku"] == "uld-jacket" for p in found)
    (presented,) = offer_events(chat, "offer.presented")
    assert presented["total_cents"] == JACKET_TOTAL and presented["category"] == "clothing"
    # The card's budget bar: the starter clothing budget, nothing spent yet.
    assert (presented["budget_cents"], presented["budget_spent_cents"]) == (20_000, 0)
    assert chat.decide(chat.offer.id, True)
    wait(lambda: chat.status == "idle")

    (order,) = chat.store.state.orders
    assert order.total_cents == JACKET_TOTAL
    (outcome,) = offer_events(chat, "offer.decided")
    assert outcome["outcome"] == "bought" and outcome["order_id"] == order.id
    assert clothing(book)["spent_cents"] == JACKET_TOTAL
    spent = book.view()["spending"]  # one line each for the item, tax and shipping
    assert {r["order_id"] for r in spent} == {order.id}
    assert sum(r["amount_cents"] for r in spent) == JACKET_TOTAL
    assert chat.agent.history[-1]["content"][0]["text"] == "Bought it."


def test_not_now_records_a_declined_outcome_and_spends_nothing():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    chat = chat_with(BUY_STEPS, book)
    chat.send("A jacket")
    wait(lambda: chat.offer is not None)
    chat.decide(chat.offer.id, False)
    wait(lambda: chat.status == "idle")
    assert offer_events(chat, "offer.decided")[0]["outcome"] == "declined"
    assert chat.store.state.orders == [] and clothing(book)["spent_cents"] == 0
    assert book.view()["spending"] == []


# --- Over budget: blocked at Buy, a rule change proposed, Confirm or Decline ------------------

RAISE = [
    "propose_policy_change",
    {"change": {"kind": "set_category", "category": "clothing", "budget_cents": 9_000}},
]


def blocked_then_raise(book: RulesBook) -> ChatSession:
    """A $50 clothing budget, the $84.14 jacket blocked at Buy, then a proposed raise to $90."""
    book.change({"kind": "set_category", "category": "clothing", "budget_cents": 5_000})
    steps = [[QUOTE], [OFFER], [RAISE], [OFFER], "Bought it on your new budget."]
    chat = chat_with(steps, book)
    chat.send("Buy me the down jacket")
    wait(lambda: chat.offer is not None)
    # The card opens (the block is at Buy, not at offer time) and shows the budget is short.
    assert chat.offer.budget_left_cents == 5_000 and chat.offer.total_cents > 5_000
    chat.decide(chat.offer.id, True)
    wait(lambda: chat.pending is not None)
    assert "clothing budget" in tool_result(chat, "not_bought")["reason"]
    assert payments(chat) == []
    return chat


def test_over_budget_confirm_applies_the_raise_and_the_next_card_buys():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    chat = blocked_then_raise(book)
    assert chat.reply(True, chat.pending["quote_id"])
    wait(lambda: chat.offer is not None and chat.offer.id == "offer-2")
    chat.decide("offer-2", True)
    wait(lambda: chat.status == "idle")
    assert [p["amount_cents"] for p in payments(chat)] == [JACKET_TOTAL]
    row = clothing(book)
    assert (row["budget_cents"], row["spent_cents"]) == (9_000, JACKET_TOTAL)
    assert book.view()["history"][0]["channel"] == "chat"


def test_over_budget_decline_leaves_the_rules_as_they_were():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    chat = blocked_then_raise(book)
    version = book.view()["version"]
    assert chat.reply(False, chat.pending["quote_id"])
    # The scripted agent offers again anyway: the old budget still blocks it.
    wait(lambda: chat.offer is not None and chat.offer.id == "offer-2")
    chat.decide("offer-2", True)
    wait(lambda: chat.status == "idle")
    assert payments(chat) == []
    assert tool_result(chat, "declined")["status"] == "declined"
    v = book.view()
    assert v["version"] == version and v["waiting"] == []
    assert clothing(book)["budget_cents"] == 5_000 and clothing(book)["spent_cents"] == 0


def test_a_budget_lowered_on_my_rules_while_the_card_is_open_blocks_the_buy():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    chat = chat_with(BUY_STEPS, book)
    chat.send("A jacket")
    wait(lambda: chat.offer is not None)
    book.change({"kind": "set_category", "category": "clothing", "budget_cents": 5_000})
    chat.decide(chat.offer.id, True)
    wait(lambda: chat.status == "idle")
    assert payments(chat) == []  # demo-day.md: "rules ... are checked again at that moment"


def test_an_exception_confirmed_in_the_chat_still_buys_after_my_rules_change():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    book.change({"kind": "set_category", "category": "clothing", "max_item_cents": 5_000})
    exception = [
        "propose_policy_change",
        {"change": {"kind": "exception", "merchant": "uniqlo", "quote_id": "q-1"}},
    ]
    chat = chat_with([[QUOTE], [OFFER], [exception], [OFFER], "Bought, as an exception."], book)
    chat.send("Buy me the down jacket")
    wait(lambda: chat.offer is not None)
    chat.decide(chat.offer.id, True)  # blocked: over the $50 cap for one item
    wait(lambda: chat.pending is not None)
    assert chat.reply(True, chat.pending["quote_id"])
    wait(lambda: chat.offer is not None and chat.offer.id == "offer-2")
    book.change({"kind": "set_category", "category": "clothing", "budget_cents": 5_000})
    chat.decide("offer-2", True)
    wait(lambda: chat.status == "idle")
    assert [p["amount_cents"] for p in payments(chat)] == [JACKET_TOTAL]
    assert chat.policy.policy.categories["clothing"].budget_cents == 5_000  # reloaded at Buy
    assert chat.policy.state.exceptions[0].used_at is not None


def test_a_raise_confirmed_in_the_chat_still_counts_after_my_rules_change():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    chat = blocked_then_raise(book)
    assert chat.reply(True, chat.pending["quote_id"])
    wait(lambda: chat.offer is not None and chat.offer.id == "offer-2")
    book.change({"kind": "set_category", "category": "electronics", "budget_cents": 1_000})
    chat.decide("offer-2", True)
    wait(lambda: chat.status == "idle")
    assert [p["amount_cents"] for p in payments(chat)] == [JACKET_TOTAL]
    categories = chat.policy.policy.categories
    assert (categories["clothing"].budget_cents, categories["electronics"].budget_cents) == (
        9_000,
        1_000,
    )
    assert clothing(book)["budget_cents"] == 9_000


# --- Memory across chats ----------------------------------------------------------------------


def test_an_address_and_a_size_saved_in_one_chat_are_known_in_the_next():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    remember = [
        "memory_write",
        {"preferences": {"jacket_size": "M"}, "addresses": {"home": HOME}},
    ]
    first = chat_with([[remember], "Saved your size and address."], book)
    first.send("I wear M. Ship to 450 Serra Mall, Stanford CA 94305.")
    wait(lambda: first.status == "idle")

    second = chat_with([[["memory_read", {}]], "You wear M; it ships to Serra Mall."], book)
    known = second.memory.read()
    assert known["preferences"] == {"jacket_size": "M"}
    assert known["addresses"]["home"]["line1"] == "450 Serra Mall"
    second.send("What do you know about me?")
    wait(lambda: second.status == "idle")
    assert "450 Serra Mall" in json.dumps(tool_result(second, "jacket_size"))


def test_a_size_saved_in_one_chat_survives_a_turn_in_another_open_chat():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    older = chat_with(["Hi."], book)  # opened first, e.g. an earlier visitor's chat
    newer = chat_with([[["memory_write", {"preferences": {"jacket_size": "M"}}]], "Saved."], book)
    newer.send("I wear M")
    wait(lambda: newer.status == "idle")
    older.send("hello")
    wait(lambda: older.status == "idle")
    assert book.store.get("chat_memory")["preferences"] == {"jacket_size": "M"}


def remember(**preferences: Any) -> list:
    return [["memory_write", {"preferences": preferences}]]


def saved_preferences(book: RulesBook) -> dict[str, Any]:
    return book.store.get("chat_memory")["preferences"]


def test_two_open_chats_saving_different_keys_keep_both():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    a = chat_with([remember(jacket_size="M"), "Saved.", "Hi."], book)
    b = chat_with([remember(shoe_size="9"), "Saved.", "Hi."], book)
    a.send("I wear M")
    wait(lambda: a.status == "idle")
    b.send("My shoes are 9")
    wait(lambda: b.status == "idle")
    assert saved_preferences(book) == {"jacket_size": "M", "shoe_size": "9"}
    a.send("hello")
    wait(lambda: a.status == "idle")
    assert saved_preferences(book) == {"jacket_size": "M", "shoe_size": "9"}
    assert a.memory.read()["preferences"]["shoe_size"] == "9"  # refreshed at the turn's start


def test_two_open_chats_saving_the_same_key_keep_the_last_turns_value():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    a = chat_with(
        [remember(jacket_size="M"), "Saved.", "Hi.", remember(jacket_size="S"), "Ok."], book
    )
    b = chat_with([remember(jacket_size="L"), "Saved."], book)
    a.send("I wear M")
    wait(lambda: a.status == "idle")
    b.send("Actually L")
    wait(lambda: b.status == "idle")
    a.send("hello")  # a turn that doesn't touch the size leaves b's L
    wait(lambda: a.status == "idle")
    assert saved_preferences(book) == {"jacket_size": "L"}
    assert a.memory.read()["preferences"] == {"jacket_size": "L"}
    a.send("Make it S")
    wait(lambda: a.status == "idle")
    assert saved_preferences(book) == {"jacket_size": "S"}


class ForgetArgs(BaseModel):
    pass


def test_a_key_deleted_in_one_chat_stays_deleted_after_a_turn_in_another():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    a = chat_with(
        [remember(jacket_size="M", shoe_size="9"), "Saved.", [["forget", {}]], "Ok."], book
    )
    a.send("I wear M and 9")
    wait(lambda: a.status == "idle")
    b = chat_with(["Hi."], book)  # opened knowing both sizes
    assert b.memory.read()["preferences"] == {"jacket_size": "M", "shoe_size": "9"}

    def forget(_: Any) -> dict[str, Any]:
        a.memory.state.preferences.pop("jacket_size")
        return a.memory.read()

    # No tool deletes from memory yet; this one stands in for one.
    a.toolbox.tools["forget"] = Tool("forget", "Forget the jacket size", ForgetArgs, forget)
    a.send("Forget my jacket size")
    wait(lambda: a.status == "idle")
    assert saved_preferences(book) == {"shoe_size": "9"}
    b.send("hello")
    wait(lambda: b.status == "idle")
    assert saved_preferences(book) == {"shoe_size": "9"}
    assert b.memory.read()["preferences"] == {"shoe_size": "9"}


# --- Two chats, one budget, simultaneous clicks -----------------------------------------------


def race_two_buy_clicks() -> None:
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    book.change({"kind": "set_category", "category": "clothing", "budget_cents": 10_000})
    a, b = chat_with(BUY_STEPS, book), chat_with(BUY_STEPS, book)
    a.send("jacket")
    b.send("jacket")
    wait(lambda: a.offer is not None and b.offer is not None)  # both cards see $100 left
    go = threading.Barrier(2)

    def click(chat: ChatSession) -> None:
        go.wait()
        chat.decide(chat.offer.id, True)

    clicks = [threading.Thread(target=click, args=(c,)) for c in (a, b)]
    for t in clicks:
        t.start()
    for t in clicks:
        t.join()
    wait(lambda: a.status == "idle" and b.status == "idle")
    assert len(payments(a)) + len(payments(b)) == 1
    assert clothing(book)["spent_cents"] == JACKET_TOTAL


def test_two_buy_clicks_at_the_same_moment_cannot_both_spend_the_budget():
    for _ in range(5):  # a race shows up only sometimes; try it a few times
        race_two_buy_clicks()


# --- My rules edits through the console reach the next chat turn ---------------------------


def test_my_rules_edits_over_http_apply_on_the_next_chat_turn(tmp_path):
    import urllib.request

    steps = ["Hi.", [QUOTE], [OFFER], "Your budget blocked it."]
    console = Console(runs_dir=tmp_path, chat_model=lambda: Oracle(steps).model())
    server = make_server(console, port=0)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def post(path: str, body: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(base + path, data=json.dumps(body).encode())
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())

    try:
        chat = console.chat(post("/api/chat", {})["id"])
        post(f"/api/chat/{chat.id}/message", {"text": "hello"})
        wait(lambda: chat.status == "idle")
        assert "clothing: $0.00 of $200.00" in chat.agent.history[0]["content"]
        change = {"kind": "set_category", "category": "clothing", "budget_cents": 5_000}
        post("/api/rules/change", {"change": change})
        post(f"/api/chat/{chat.id}/message", {"text": "Buy me the down jacket"})
        wait(lambda: chat.offer is not None)
        user_texts = [m["content"] for m in chat.agent.history if isinstance(m["content"], str)]
        assert "clothing: $0.00 of $50.00" in user_texts[-1]
        post(f"/api/chat/{chat.id}/offer/{chat.offer.id}", {"buy": True})
        wait(lambda: chat.status == "idle")
        assert payments(chat) == []
        assert "clothing budget" in tool_result(chat, "not_bought")["reason"]
    finally:
        server.shutdown()
        server.server_close()


# --- Real stores (Crossmint) through the console, with fakes --------------------------------


@pytest.fixture
def real_console(tmp_path, monkeypatch):
    """The console as on the demo laptop, with fake Crossmint and no real-store search."""
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    account = FakeCrossmintAccount()
    fakes: list[FakeCrossmint] = []

    def client() -> FakeCrossmint:
        fakes.append(FakeCrossmint())
        return fakes[-1]

    console = Console(
        runs_dir=tmp_path,
        chat_model=lambda: Oracle(REAL_STEPS).model(),
        crossmint_account=account,
        crossmint_client=client,
    )
    console.wallet.clock = lambda: NOW
    console.wallet.set_session(token(), "kevin@example.com")
    console.wallet.save_card(account.add_card(), "Visa ending 4242")
    console.wallet.save_address(ADDRESS)
    return console, fakes


def open_real_card(console: Console) -> ChatSession:
    chat = console.chat(console.chat_start()["id"])
    chat.send("Buy this sticker pack: https://shop.example.com/products/sticker-pack")
    wait(lambda: chat.offer is not None)
    return chat


def settle(chat: ChatSession) -> dict[str, Any]:
    wait(lambda: chat.status in ("idle", "error"))
    return offer_events(chat, "offer.decided")[-1]


def test_real_money_on_buy_without_the_approval_step_pays_nothing(real_console):
    console, fakes = real_console
    console.wallet_call("real", {"on": True})
    chat = open_real_card(console)
    assert chat.offer.real is True
    console.chat_offer(chat.id, chat.offer.id, {"buy": True})  # skipped /approval
    assert settle(chat)["outcome"] == "not_bought"
    assert fakes[0].payments == [] and console.book.view()["spending"] == []


def test_real_money_on_approval_then_buy_pays_once(real_console):
    console, fakes = real_console
    console.wallet_call("real", {"on": True})
    chat = open_real_card(console)
    offer_id = chat.offer.id
    assert console.chat_authorize(chat.id, offer_id)["status"] == "ready"
    assert console.chat_authorize(chat.id, offer_id)["status"] == "ready"  # a double click
    console.chat_offer(chat.id, offer_id, {"buy": True})
    assert settle(chat)["outcome"] == "bought"
    assert len(fakes[0].payments) == 1
    (spent,) = console.book.view()["spending"]
    assert spent["real"] is True


def test_wallet_switch_off_means_the_click_stops_at_the_payment_step(real_console):
    console, fakes = real_console
    chat = open_real_card(console)
    assert chat.offer.real is False
    assert console.chat_authorize(chat.id, chat.offer.id) == {"status": "dry_run"}
    console.chat_offer(chat.id, chat.offer.id, {"buy": True})
    assert settle(chat)["outcome"] == "dry_run"
    assert fakes[0].payments == [] and fakes[0].cancelled == ["run-1"]


# --- Fallbacks from the "when something breaks" table ---------------------------------------


class CrossmintDown(FakeCrossmint):
    def start(self, url: str, task: str, max_cost_cents: int) -> dict[str, Any]:
        raise CrossmintError("unavailable", "Crossmint answered 503", status=503)


def test_crossmint_down_is_a_tool_error_the_agent_can_explain_and_nothing_is_charged():
    w = real_wallet(real=True)
    chat = ChatSession(
        "t",
        Oracle([[START], "Crossmint is down, so I can't check out there right now."]).model(),
        w.book,
        clock=lambda: NOW,
        wallet=w,
        crossmint_client=CrossmintDown(),
    )
    chat.send("Buy this sticker pack")
    wait(lambda: chat.status == "idle")
    result = next(
        b
        for m in chat.agent.history
        if m["role"] == "user" and isinstance(m["content"], list)
        for b in m["content"]
        if b.get("type") == "tool_result"
    )
    assert result["is_error"] and "503" in result["content"]
    assert chat.offer is None and w.book.view()["spending"] == []


def test_serpapi_down_is_a_tool_error_and_the_chat_stays_usable(tmp_path):
    w = real_wallet()
    reader, _ = pages()
    down = SerpApiSearch("sk-test", fetch=FakeSerpApi(status=503), cache_dir=tmp_path)
    steps = [SEARCH_STEPS[0], "Store search is down; want the sandbox clothing store?", "Sure."]
    chat = ChatSession(
        "t",
        Oracle(steps).model(),
        w.book,
        clock=lambda: NOW,
        wallet=w,
        crossmint_client=FakeCrossmint(),
        search_client=down,
        page_reader=reader,
    )
    chat.send("Merino crew socks under $25")
    wait(lambda: chat.status == "idle")
    assert chat.error is None
    errors = [
        b
        for m in chat.agent.history
        if m["role"] == "user" and isinstance(m["content"], list)
        for b in m["content"]
        if b.get("type") == "tool_result" and b.get("is_error")
    ]
    assert errors and "shopping_search" not in str(chat.offer)
    chat.send("ok")
    wait(lambda: chat.status == "idle")
    assert chat.error is None and w.book.view()["spending"] == []


def test_the_search_path_reaches_a_card_with_working_search(tmp_path):
    """The control for the SerpApi-down test: the same chat, search up, reaches the card."""
    w = real_wallet()
    reader, _ = pages()
    chat = ChatSession(
        "t",
        Oracle(SEARCH_STEPS).model(),
        w.book,
        clock=lambda: NOW,
        wallet=w,
        crossmint_client=FakeCrossmint(total="19.71", store="Basics"),
        search_client=search_client(tmp_path),
        page_reader=reader,
    )
    chat.send("Merino crew socks under $25")
    wait(lambda: chat.offer is not None)
    assert chat.offer.total_cents == 1971
    chat.decide(chat.offer.id, False)
    wait(lambda: chat.status == "idle")


def test_a_chat_with_no_answer_on_the_card_buys_nothing_and_says_so():
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    chat = chat_with(BUY_STEPS, book, offer_timeout=0.05)
    started = time.monotonic()
    chat.send("A jacket")
    wait(lambda: chat.status == "idle")
    assert time.monotonic() - started < 5
    assert offer_events(chat, "offer.decided")[0]["outcome"] == "no_answer"
    assert chat.offer is None and book.view()["spending"] == []
    assert not chat.decide("offer-1", True)  # a late click lands on nothing
