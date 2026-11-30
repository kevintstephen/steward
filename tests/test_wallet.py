"""The wallet and real purchases through the chat, against the fake Crossmint. No network."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from steward.commerce.crossmint import FakeCrossmint
from steward.commerce.ledger import SpendRecord
from steward.commerce.rules_book import RulesBook
from steward.commerce.store import MemoryStore
from steward.commerce.wallet import Wallet
from steward.console.chat import ChatSession
from steward.console.server import Console, make_server
from steward.eval.validate import Oracle
from steward.sandbox.world import ServiceError

PT = timezone(timedelta(hours=-8))
NOW = datetime(2026, 11, 29, 9, tzinfo=PT)
URL = "https://shop.example.com/products/sticker-pack"
IDS = {
    "crossmint_user_id": "user-abc123",
    "buyer_profile_id": "buyer-secret-9876",
    "order_intent_id": "intent-secret-5555",
    "card_label": "Visa ending 4242",
}
ENV_ON = {"CROSSMINT_SERVER_KEY": "sk_secret_key", "STEWARD_REAL_PURCHASE": "1"}
START = [
    "real_store_start",
    {
        "url": URL,
        "instructions": "One sticker pack, standard shipping",
        "max_total_cents": 2000,
        "category": "household",
    },
]
OFFER = ["offer_purchase", {"merchant": "crossmint", "quote_id": "run-1", "why": "As asked"}]
STEPS = [[START], [OFFER], "Done."]


def book() -> RulesBook:
    return RulesBook(MemoryStore(), clock=lambda: NOW)


def wallet(env=None, b=None, real=False) -> Wallet:
    w = Wallet(b or book(), env=ENV_ON if env is None else env, clock=lambda: NOW)
    w.set_card(**IDS)
    if real:
        w.set_real(True, "BUY")
    return w


def chat(
    w: Wallet, fake: FakeCrossmint | None = None, steps=STEPS
) -> tuple[ChatSession, FakeCrossmint]:
    fake = fake or FakeCrossmint()
    c = ChatSession(
        "t", Oracle(steps).model(), w.book, clock=lambda: NOW, wallet=w, crossmint_client=fake
    )
    return c, fake


def wait(condition, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def buy(c: ChatSession, yes: bool = True) -> dict[str, Any]:
    c.send("Buy this sticker pack: " + URL)
    wait(lambda: c.offer is not None)
    offer = c.offer.model_dump()
    c.decide(c.offer.id, yes)
    wait(lambda: c.status in ("idle", "error"))
    return offer


def decided(c: ChatSession) -> dict[str, Any]:
    return next(e.payload for e in reversed(c.world.bus.log) if e.topic == "offer.decided")


# --- The wallet ---------------------------------------------------------------------------


def test_the_wallet_starts_with_no_card_and_real_money_off():
    v = Wallet(book(), env={}, clock=lambda: NOW).view()
    assert (v["card_label"], v["ready"], v["real_money"], v["real_on"]) == ("", False, False, False)
    assert (v["per_purchase_cap_cents"], v["monthly_cap_cents"]) == (2_500, 5_000)


def test_the_view_shows_only_the_ends_of_the_ids_and_never_the_key():
    v = json.dumps(wallet().view())
    assert "intent-secret-5555" not in v and "buyer-secret-9876" not in v
    assert "sk_secret_key" not in v and "...5555" in v and "Visa ending 4242" in v


def test_a_card_number_as_the_label_is_refused():
    w = Wallet(book(), env=ENV_ON, clock=lambda: NOW)
    with pytest.raises(ValueError, match="not a card number"):
        w.set_card(**{**IDS, "card_label": "4242 4242 4242 4242"})


def test_ids_with_spaces_or_missing_are_refused():
    w = Wallet(book(), env=ENV_ON, clock=lambda: NOW)
    with pytest.raises(ValueError):
        w.set_card(**{**IDS, "order_intent_id": "two words"})
    with pytest.raises(ValueError):
        w.set_card(**{**IDS, "buyer_profile_id": ""})


def test_real_money_needs_the_env_switch_typed_buy_and_a_card():
    w = wallet()
    with pytest.raises(ValueError, match="type BUY"):
        w.set_real(True, "yes")
    w.set_real(True, "BUY")
    assert w.real_enabled()
    assert not wallet(env={"CROSSMINT_SERVER_KEY": "k"}, real=True).real_enabled()  # no env switch
    no_key = Wallet(book(), env={"STEWARD_REAL_PURCHASE": "1"}, clock=lambda: NOW)
    no_key.set_card(**IDS)
    with pytest.raises(ValueError, match="CROSSMINT_SERVER_KEY"):
        no_key.set_real(True, "BUY")


def test_a_new_card_turns_real_money_back_off():
    w = wallet(real=True)
    w.set_card(**{**IDS, "order_intent_id": "intent-new-1"})
    assert not w.real_enabled()


def test_pausing_stops_real_money_until_resumed():
    w = wallet(real=True)
    w.on_unconfirmed("run-7")
    assert not w.real_enabled() and "run-7" in w.view()["pause_reason"]
    w.set_paused(False)
    assert w.real_enabled()


def test_caps_are_checked_and_have_a_ceiling():
    b = book()
    w = wallet(b=b, real=True)
    with pytest.raises(ServiceError, match="over your \\$25.00 cap"):
        w.check_purchase(2_600)
    b.add_spending(
        [
            SpendRecord(
                at=NOW, merchant="crossmint", category="household", amount_cents=4_000, real=True
            )
        ]
    )
    with pytest.raises(ServiceError, match="monthly cap"):
        w.check_purchase(2_000)
    w.check_purchase(900)
    with pytest.raises(ValueError):
        w.set_caps(1_000_000, 1_000_000)
    with pytest.raises(ValueError):
        w.set_caps(3_000, 2_000)


def test_ids_from_env_prefill_a_new_wallet():
    env = {
        "CROSSMINT_USER_ID": "u1",
        "CROSSMINT_BUYER_PROFILE_ID": "b1",
        "CROSSMINT_ORDER_INTENT_ID": "i1",
        "CROSSMINT_SERVER_KEY": "k",
    }
    assert Wallet(book(), env=env, clock=lambda: NOW).ready()


# --- Real purchases through the chat ---------------------------------------------------------


def test_with_real_money_off_buy_stops_at_the_payment_step():
    w = wallet()
    c, fake = chat(w)
    offer = buy(c)
    assert offer["real"] is False and offer["total_cents"] == 847
    assert decided(c)["outcome"] == "dry_run"
    assert fake.payments == [] and fake.cancelled == ["run-1"]
    assert w.book.view()["spending"] == []


def test_with_real_money_on_buy_pays_once_and_records_it_as_real():
    w = wallet(real=True)
    c, fake = chat(w)
    offer = buy(c)
    assert offer["real"] is True and offer["link"] == URL
    assert fake.payments == ["req-pay"]
    d = decided(c)
    assert (d["outcome"], d["order_id"], d["total_cents"], d["real"]) == (
        "bought",
        "#1001",
        847,
        True,
    )
    spending = w.book.view()["spending"]
    assert [(r["amount_cents"], r["real"]) for r in spending] == [(847, True)]
    assert w.real_spent_this_month() == 847


def test_the_real_money_caps_apply_at_the_click():
    w = wallet(real=True)
    w.set_caps(500, 5_000)
    c, fake = chat(
        w, steps=[[["real_store_start", {**START[1], "max_total_cents": 400}]], [OFFER], "Done."]
    )
    # The store's total ($8.47) comes back over the $5 cap.
    buy(c)
    assert fake.payments == []
    assert decided(c)["outcome"] == "not_bought"


def test_your_rules_still_apply_to_a_real_purchase():
    w = wallet(real=True)
    w.book.change({"kind": "set_category", "category": "household", "budget_cents": 500})
    c, fake = chat(w)
    buy(c)
    assert fake.payments == []
    assert "household budget" in decided(c)["reason"]


def test_not_now_cancels_the_real_checkout():
    w = wallet(real=True)
    c, fake = chat(w)
    buy(c, yes=False)
    assert fake.payments == [] and fake.cancelled == ["run-1"]


def test_an_unknown_outcome_pauses_real_purchases():
    w = wallet(real=True)
    fake = FakeCrossmint(after_payment={"runId": "run-1", "status": "running"})
    c, _ = chat(w, fake)
    c.real_store.timeout_seconds = 0.0
    buy(c)
    assert decided(c)["outcome"] == "unconfirmed"
    assert w.view()["paused"] and not w.real_enabled()


def test_only_one_real_payment_per_chat():
    w = wallet(real=True)
    c, _ = chat(w, steps=[[START], [OFFER], "Done.", [START], "Can't."])
    buy(c)
    c.send("buy another")
    wait(lambda: c.status in ("idle", "error"))
    results = [
        b["content"]
        for m in c.agent.history
        if m["role"] == "user" and isinstance(m["content"], list)
        for b in m["content"]
        if b.get("type") == "tool_result"
    ]
    assert any("already_paid" in r for r in results)


def test_no_secret_reaches_the_agent_the_page_or_the_saved_chat(tmp_path):
    w = wallet(real=True)
    fake = FakeCrossmint()
    c = ChatSession(
        "t",
        Oracle(STEPS).model(),
        w.book,
        clock=lambda: NOW,
        wallet=w,
        crossmint_client=fake,
        chats_dir=tmp_path,
    )
    buy(c)
    seen = json.dumps(c.state()) + json.dumps(c.agent.history, default=str)
    seen += (tmp_path / "t.json").read_text()
    for secret in ("intent-secret-5555", "buyer-secret-9876", "sk_secret_key"):
        assert secret not in seen


def test_without_a_crossmint_key_the_chat_has_no_real_store():
    w = Wallet(book(), env={}, clock=lambda: NOW)
    c = ChatSession("t", Oracle([]).model(), w.book, clock=lambda: NOW, wallet=w)
    assert c.real_store is None and "real_store_start" not in c.toolbox.tools


# --- The wallet routes ---------------------------------------------------------------------


def call(url: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setenv("CROSSMINT_SERVER_KEY", "sk_secret_key")
    monkeypatch.setenv("STEWARD_REAL_PURCHASE", "1")
    server = make_server(Console(runs_dir=tmp_path), port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_the_page_saves_a_card_turns_real_money_on_and_off(base):
    status, v = call(f"{base}/api/wallet/card", IDS)
    assert status == 200 and v["ready"] and v["card_label"] == "Visa ending 4242"
    assert call(f"{base}/api/wallet/real", {"on": True, "typed": "buy"})[0] == 400
    status, v = call(f"{base}/api/wallet/real", {"on": True, "typed": "BUY"})
    assert status == 200 and v["real_money"]
    status, v = call(f"{base}/api/wallet/pause", {"paused": True})
    assert v["paused"] and not v["real_money"]
    status, v = call(
        f"{base}/api/wallet/caps", {"per_purchase_cents": 1_000, "monthly_cents": 3_000}
    )
    assert (v["per_purchase_cap_cents"], v["monthly_cap_cents"]) == (1_000, 3_000)
    assert "intent-secret" not in json.dumps(call(f"{base}/api/wallet")[1])


def test_bad_wallet_requests_are_refused(base):
    assert call(f"{base}/api/wallet/real", {"on": "yes"})[0] == 400
    assert call(f"{base}/api/wallet/caps", {"per_purchase_cents": "lots"})[0] == 400
    assert call(f"{base}/api/wallet/nope", {})[0] == 404


def test_other_websites_cannot_turn_on_real_money(base):
    call(f"{base}/api/wallet/card", IDS)
    status, _ = call(
        f"{base}/api/wallet/real",
        {"on": True, "typed": "BUY"},
        headers={"Origin": "http://evil.example"},
    )
    assert status == 403
    assert not call(f"{base}/api/wallet")[1]["real_money"]


# --- Found in review: one decision at the click, and money that may have moved -------------


class Hooked(FakeCrossmint):
    """A fake whose reads and payments can run a hook, to act in the gap before paying."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.on_read = None
        self.on_pay = None
        self.order_intent_id = "intent-secret-5555"
        self.paid_with: list[str] = []

    def read(self, run_id: str) -> dict[str, Any]:
        if self.on_read is not None:
            self.on_read()
        return super().read(run_id)

    def pay(self, run_id: str, request_id: str) -> None:
        self.paid_with.append(self.order_intent_id)
        if self.on_pay is not None:
            self.on_pay()
        super().pay(run_id, request_id)


def open_offer(c: ChatSession) -> None:
    c.send("Buy this sticker pack: " + URL)
    wait(lambda: c.offer is not None)


def click(c: ChatSession) -> None:
    c.decide(c.offer.id, True)
    wait(lambda: c.status in ("idle", "error"))


def test_a_dry_run_card_never_pays_even_if_real_money_comes_on_before_the_click():
    w = wallet()
    c, fake = chat(w)
    open_offer(c)
    assert c.offer.real is False
    w.set_real(True, "BUY")
    click(c)
    assert fake.payments == [] and decided(c)["outcome"] == "dry_run"


def test_real_money_turned_on_during_the_last_check_does_not_pay():
    w = wallet(real=True)
    fake = Hooked()
    c, _ = chat(w, fake)
    open_offer(c)
    w.set_real(False)  # off at the click
    fake.on_read = lambda: w.set_real(True, "BUY")  # back on while the total is re-read
    click(c)
    assert fake.payments == []


def test_real_money_turned_off_during_the_last_check_stops_the_payment():
    w = wallet(real=True)
    fake = Hooked()
    c, _ = chat(w, fake)
    open_offer(c)
    fake.on_read = lambda: w.set_real(False)
    click(c)
    assert fake.payments == [] and decided(c)["outcome"] == "dry_run"


def test_an_overcharge_is_recorded_and_pauses_real_purchases():
    w = wallet(real=True)
    fake = FakeCrossmint()
    fake.after_payment = fake.receipt("19.99")
    c, _ = chat(w, fake)
    buy(c)
    assert w.real_spent_this_month() == 1_999
    assert w.view()["paused"] and "$19.99" in w.view()["pause_reason"]


def test_an_unknown_outcome_counts_against_real_spending():
    w = wallet(real=True)
    fake = FakeCrossmint(after_payment={"runId": "run-1", "status": "running"})
    c, _ = chat(w, fake)
    c.real_store.timeout_seconds = 0.0
    buy(c)
    assert w.real_spent_this_month() == 847


def test_a_real_purchase_needs_a_known_budget_category():
    w = wallet(real=True)
    no_category = ["real_store_start", {**START[1], "category": ""}]
    c, fake = chat(w, steps=[[no_category], [OFFER], "Done."])
    buy(c)
    assert fake.payments == [] and decided(c)["outcome"] == "not_bought"
    assert "needs a budget category" in decided(c)["reason"]
    assert fake.cancelled == ["run-1"]


def test_a_payment_in_flight_pauses_real_purchases_until_it_settles():
    w = wallet(real=True)
    fake = Hooked()
    seen = []
    fake.on_pay = lambda: seen.append((w.view()["paused"], w.view()["pause_reason"]))
    c, _ = chat(w, fake)
    buy(c)
    assert seen == [(True, "a payment is in flight for checkout run-1")]
    assert not w.view()["paused"]  # lifted once the order was confirmed


def test_the_card_on_file_when_paying_is_the_one_charged():
    w = wallet(real=True)
    fake = Hooked()
    c, _ = chat(w, fake)
    open_offer(c)
    w.set_card(**{**IDS, "order_intent_id": "intent-new-7777"})
    w.set_real(True, "BUY")
    click(c)
    assert fake.paid_with == ["intent-new-7777"]


def test_clearing_spending_keeps_real_purchases():
    w = wallet(real=True)
    c, _ = chat(w)
    buy(c)
    w.book.add_spending(
        [SpendRecord(at=NOW, merchant="uniqlo", category="clothing", amount_cents=500)]
    )
    assert [r["real"] for r in w.book.clear_spending()["spending"]] == [True]


def test_the_card_shows_the_stores_web_address():
    w = wallet(real=True)
    c, _ = chat(w)
    offer = buy(c, yes=False)
    assert "(shop.example.com)" in offer["detail"]


def test_the_page_refuses_missing_ids(base):
    status, _ = call(f"{base}/api/wallet/card", {**IDS, "order_intent_id": None})
    assert status == 400 and not call(f"{base}/api/wallet")[1]["ready"]
