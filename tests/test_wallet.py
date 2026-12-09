"""The wallet and real purchases through the chat, against fake Crossmint. No network."""

from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from steward.commerce.crossmint import CrossmintError, FakeCrossmint, FakeCrossmintAccount
from steward.commerce.ledger import SpendRecord
from steward.commerce.rules_book import RulesBook
from steward.commerce.store import MemoryStore
from steward.commerce.wallet import Wallet, address_profile
from steward.console.chat import ChatSession
from steward.console.server import Console, make_server
from steward.eval.validate import Oracle
from steward.sandbox.world import ServiceError

PT = timezone(timedelta(hours=-8))
NOW = datetime(2026, 11, 29, 9, tzinfo=PT)
URL = "https://shop.example.com/products/sticker-pack"
ENV_ON: dict[str, str] = {}
ADDRESS = {
    "first_name": "Kevin",
    "last_name": "Stephen",
    "line1": "450 Serra Mall",
    "city": "Stanford",
    "state": "ca",
    "postal_code": "94305",
}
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


def token(user: str = "user-test-1", exp: float = 4_102_444_800) -> str:
    """A Stytch-shaped session JWT (unsigned: only Crossmint checks signatures)."""

    def part(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'RS256'})}.{part({'sub': user, 'exp': exp})}.jwt-secret-signature"


def book() -> RulesBook:
    return RulesBook(MemoryStore(), clock=lambda: NOW)


def wallet(
    env: dict[str, str] | None = None,
    b: RulesBook | None = None,
    real: bool = False,
    account: FakeCrossmintAccount | None = None,
    card: bool = True,
    address: bool = True,
) -> Wallet:
    account = account or FakeCrossmintAccount()
    w = Wallet(b or book(), env=ENV_ON if env is None else env, clock=lambda: NOW, account=account)
    w.set_session(token(), "kevin@example.com")
    if card:
        w.save_card(account.add_card(), "Visa ending 4242")
    if address:
        w.save_address(ADDRESS)
    if real:
        w.set_real(True)
    return w


def account_of(w: Wallet) -> FakeCrossmintAccount:
    return w._account


def chat(
    w: Wallet,
    fake: FakeCrossmint | None = None,
    steps=STEPS,
    chats_dir=None,
    **kwargs: Any,
) -> tuple[ChatSession, FakeCrossmint]:
    fake = fake or FakeCrossmint()
    c = ChatSession(
        "t",
        Oracle(steps).model(),
        w.book,
        clock=lambda: NOW,
        wallet=w,
        crossmint_client=fake,
        chats_dir=chats_dir,
        **kwargs,
    )
    return c, fake


def wait(condition, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def open_offer(c: ChatSession) -> None:
    c.send("Buy this sticker pack: " + URL)
    wait(lambda: c.offer is not None)


def click(c: ChatSession, yes: bool = True) -> None:
    c.decide(c.offer.id, yes)
    wait(lambda: c.status in ("idle", "error"))


def buy(c: ChatSession, yes: bool = True, approve: bool = True) -> dict[str, Any]:
    """What the page does: open the card; on Buy for a real card, get the approval first."""
    open_offer(c)
    offer = c.offer.model_dump()
    if yes and approve and c.offer.real:
        assert c.authorize(c.offer.id)["status"] == "ready"
    click(c, yes)
    return offer


def decided(c: ChatSession) -> dict[str, Any]:
    return next(e.payload for e in reversed(c.world.bus.log) if e.topic == "offer.decided")


# --- Signing in -------------------------------------------------------------------------------


def test_the_wallet_starts_signed_out_with_no_card_and_real_money_off():
    v = Wallet(book(), env={}, clock=lambda: NOW, account=FakeCrossmintAccount()).view()
    assert (v["signed_in"], v["card"], v["address"], v["ready"]) == (False, None, None, False)
    assert (v["real_money"], v["real_on"]) == (False, False)
    assert (v["per_purchase_cap_cents"], v["monthly_cap_cents"]) == (2_500, 5_000)


def test_a_bad_or_expired_session_is_refused():
    w = Wallet(book(), env=ENV_ON, clock=lambda: NOW, account=FakeCrossmintAccount())
    for bad in ("not-a-token", None, token(user=""), "a.b.c" * 3):
        with pytest.raises(ValueError):
            w.set_session(bad)
    with pytest.raises(ValueError, match="expired"):
        w.set_session(token(exp=NOW.timestamp() - 60))
    assert not w.signed_in()


def test_a_session_that_runs_out_signs_you_out():
    clock = {"now": NOW}
    w = Wallet(book(), env=ENV_ON, clock=lambda: clock["now"], account=FakeCrossmintAccount())
    w.set_session(token(exp=(NOW + timedelta(minutes=5)).timestamp()), "kevin@example.com")
    assert w.signed_in() and w.view()["email"] == "kevin@example.com"
    clock["now"] = NOW + timedelta(minutes=5)
    assert not w.signed_in() and not w.view()["signed_in"]


def test_the_session_never_leaves_the_wallet():
    w = wallet(real=True)
    seen = json.dumps(w.view()) + json.dumps(w.state().model_dump(mode="json"))
    seen += json.dumps(w.public_config())
    assert "jwt-secret-signature" not in seen and token() not in seen


def test_signing_in_as_another_account_clears_the_card_and_keeps_your_address():
    w = wallet(real=True)
    old_profile = w.state().buyer_profile_id
    w.set_session(token(user="someone-else"), "other@example.com")
    v = w.view()
    assert (v["card"], v["real_on"]) == (None, False)
    assert "card cleared" in v["history"][0]["what"]
    # The address is yours: it's saved at Crossmint again, for this account.
    assert v["address"]["at_crossmint"] and w.state().buyer_profile_id != old_profile


def test_the_old_pasted_ids_are_cleared_at_the_first_sign_in():
    b = book()
    b.store.put(
        "wallet",
        {"crossmint_user_id": "u1", "buyer_profile_id": "bp-old", "order_intent_id": "oi-old"},
    )
    w = Wallet(b, env=ENV_ON, clock=lambda: NOW, account=FakeCrossmintAccount())
    w.set_session(token(), "kevin@example.com")
    assert w.view()["address"] is None and not w.ready()


def test_a_card_the_networks_could_not_enroll_is_not_ready():
    w = wallet(account=FakeCrossmintAccount(registration="error"))
    assert not w.view()["card"]["ready"] and not w.ready()


def test_a_token_with_odd_characters_or_expiry_is_refused():
    w = Wallet(book(), env=ENV_ON, clock=lambda: NOW, account=FakeCrossmintAccount())
    with pytest.raises(ValueError):
        w.set_session(token() + "\nX-Evil: 1")
    with pytest.raises(ValueError, match="expiry"):
        w.set_session(token(exp=1e300))


def test_signing_out_stops_real_money():
    w = wallet(real=True)
    assert w.real_enabled()
    w.sign_out()
    assert not w.real_enabled() and w.view()["card"] is not None  # kept for next time


def test_a_session_file_restores_sign_in_after_restart(tmp_path):
    path = tmp_path / "crossmint-session.json"
    book1 = book()
    w1 = Wallet(book1, env=ENV_ON, clock=lambda: NOW, account=FakeCrossmintAccount(), session_file=path)
    w1.set_session(token(), "kevin@example.com", origin="http://127.0.0.1:8329")
    assert path.is_file() and (path.stat().st_mode & 0o777) == 0o600
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["email"] == "kevin@example.com" and "jwt" in saved
    # A new process with the same file comes back signed in (JWT still valid).
    w2 = Wallet(book1, env=ENV_ON, clock=lambda: NOW, account=FakeCrossmintAccount(), session_file=path)
    assert w2.signed_in() and w2.view()["email"] == "kevin@example.com"
    assert w2.jwt() == token()
    assert "jwt-secret-signature" not in json.dumps(w2.view())


def test_sign_out_and_expiry_clear_the_session_file(tmp_path):
    path = tmp_path / "crossmint-session.json"
    clock = {"now": NOW}
    w = Wallet(
        book(), env=ENV_ON, clock=lambda: clock["now"], account=FakeCrossmintAccount(), session_file=path
    )
    w.set_session(token(exp=(NOW + timedelta(minutes=5)).timestamp()), "kevin@example.com")
    assert path.is_file()
    w.sign_out()
    assert not path.exists() and not w.signed_in()

    w.set_session(token(exp=(NOW + timedelta(minutes=5)).timestamp()), "kevin@example.com")
    assert path.is_file()
    clock["now"] = NOW + timedelta(minutes=5)
    assert not w.signed_in() and not path.exists()


def test_a_bad_or_expired_session_file_is_ignored(tmp_path):
    path = tmp_path / "crossmint-session.json"
    path.write_text(json.dumps({"jwt": "not.a.jwt", "email": "kevin@example.com"}), encoding="utf-8")
    w = Wallet(book(), env=ENV_ON, clock=lambda: NOW, account=FakeCrossmintAccount(), session_file=path)
    assert not w.signed_in() and not path.exists()

    path.write_text(
        json.dumps({"jwt": token(exp=NOW.timestamp() - 60), "email": "kevin@example.com"}),
        encoding="utf-8",
    )
    w = Wallet(book(), env=ENV_ON, clock=lambda: NOW, account=FakeCrossmintAccount(), session_file=path)
    assert not w.signed_in() and not path.exists()


# --- Card and address -------------------------------------------------------------------------


def test_saving_a_card_enrolls_it_and_turns_real_money_off():
    w = wallet(real=True)
    account = account_of(w)
    pm = account.add_card("mastercard", "5454")
    w.save_card(pm, "Mastercard ending 5454")
    v = w.view()
    assert v["card"]["label"] == "Mastercard ending 5454" and v["card"]["ready"]
    assert account.registered[pm] == "enabled" and not v["real_on"]


def test_a_card_the_networks_are_still_enrolling_is_not_ready_yet():
    account = FakeCrossmintAccount(registration="pending")
    w = wallet(account=account)
    assert w.view()["card"]["pending"] and not w.ready()
    assert w.refresh_card()["card"]["ready"] and w.ready()


def test_a_card_number_or_a_bad_id_is_refused():
    w = wallet(card=False)
    pm = account_of(w).add_card()
    with pytest.raises(ValueError, match="not a card number"):
        w.save_card(pm, "4242 4242 4242 4242")
    for bad in ("../order-intents", "two words", "", None):
        with pytest.raises(ValueError):
            w.save_card(bad, "Visa")


def test_signed_out_nothing_reaches_crossmint():
    w = wallet(card=False, address=False)
    w.sign_out()
    with pytest.raises(CrossmintError, match="signed out"):
        w.save_card(account_of(w).add_card(), "Visa")
    v = w.save_address(ADDRESS)  # saved here for every order, not at Crossmint yet
    assert v["address"]["ship_to"].startswith("Kevin Stephen") and not v["address"]["at_crossmint"]
    assert account_of(w).profiles == {}


def test_an_address_saved_before_signing_in_goes_to_crossmint_at_sign_in():
    account = FakeCrossmintAccount()
    w = Wallet(book(), env=ENV_ON, clock=lambda: NOW, account=account)
    w.save_address(ADDRESS)
    w.set_session(token(), "kevin@example.com")
    assert w.view()["address"]["at_crossmint"] and len(account.profiles) == 1


def test_the_phone_goes_to_crossmint_in_its_format():
    w = wallet(address=False)
    w.save_address({**ADDRESS, "phone": "(908) 655-8574"})
    (profile,) = account_of(w).profiles.values()
    assert profile["contact"]["phone"] == "+19086558574"
    assert w.view()["address"]["fields"]["phone"] == "+19086558574"
    with pytest.raises(ValueError, match="phone"):
        w.save_address({**ADDRESS, "phone": "555-1234"})


def test_the_address_becomes_one_buyer_profile_updated_in_place():
    w = wallet()
    account = account_of(w)
    (profile,) = account.profiles.values()
    assert profile["shipping"] == {
        "addressLines": ["450 Serra Mall"],
        "locality": "Stanford",
        "administrativeAreaCode": "US-CA",
        "postalCode": "94305",
        "countryCode": "US",
    }
    assert profile["contact"] == {"email": "kevin@example.com"}
    w.save_address({**ADDRESS, "line1": "1 Main St"})
    assert len(account.profiles) == 1
    assert w.view()["address"]["ship_to"].startswith("Kevin Stephen, 1 Main St, Stanford")


def test_a_bad_address_is_refused():
    for bad in (
        {**ADDRESS, "state": "California"},
        {**ADDRESS, "postal_code": "9430"},
        {**ADDRESS, "line1": ""},
        {**ADDRESS, "city": 7},
        {**ADDRESS, "email": "not an email"},
    ):
        with pytest.raises(ValueError):
            address_profile(bad, "kevin@example.com")


# --- Real money -------------------------------------------------------------------------------


def test_the_switch_turns_on_only_with_a_card_and_an_address():
    w = wallet()
    w.set_real(True)
    assert w.real_enabled() and w.view()["missing"] == ""
    w.set_real(False)
    assert not w.real_enabled()
    with pytest.raises(ValueError, match="shipping address"):
        wallet(address=False).set_real(True)
    with pytest.raises(ValueError, match="card"):
        wallet(card=False).set_real(True)
    assert wallet(env={}, real=True).real_enabled()  # no .env switch any more


def test_staging_keys_leave_the_switch_off_with_a_reason():
    env = {"CROSSMINT_CLIENT_API_KEY": "ck_staging_x", "STYTCH_PUBLIC_TOKEN": "public-token-test-x"}
    w = Wallet(book(), env=env, clock=lambda: NOW)
    assert "production" in w.missing()
    with pytest.raises(ValueError, match="production"):
        w.set_real(True)


def test_keys_decide_the_environment_and_staging_has_no_store_checkouts():
    def w(**env: str) -> Wallet:
        return Wallet(book(), env=env, clock=lambda: NOW)

    staging = w(CROSSMINT_CLIENT_API_KEY="ck_staging_x", STYTCH_PUBLIC_TOKEN="public-token-test-x")
    assert staging.configured() and staging.environment() == "staging"
    assert not staging.agent_checkouts()
    live = w(CROSSMINT_CLIENT_API_KEY="ck_production_x", STYTCH_PUBLIC_TOKEN="public-token-live-x")
    assert live.agent_checkouts()
    mixed = w(CROSSMINT_CLIENT_API_KEY="ck_production_x", STYTCH_PUBLIC_TOKEN="public-token-test-x")
    assert not mixed.configured() and "live token" in mixed.config_error()
    assert not w(CROSSMINT_CLIENT_API_KEY="ck_staging_x").configured()  # no Stytch token
    assert w().public_config()["crossmint_client_key"] == ""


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


# --- Real purchases through the chat ---------------------------------------------------------


def test_with_real_money_off_buy_stops_at_the_payment_step_and_asks_no_approval():
    w = wallet()
    c, fake = chat(w)
    open_offer(c)
    assert c.offer.real is False and c.offer.total_cents == 847
    assert c.authorize(c.offer.id) == {"status": "dry_run"}
    click(c)
    assert decided(c)["outcome"] == "dry_run"
    assert fake.payments == [] and fake.cancelled == ["run-1"]
    assert account_of(w).intents == {} and w.book.view()["spending"] == []


def test_with_real_money_on_buy_pays_once_with_its_own_approval():
    w = wallet(real=True)
    c, fake = chat(w)
    offer = buy(c)
    assert offer["real"] is True and offer["link"] == URL
    (intent_id, intent) = next(iter(account_of(w).intents.items()))
    assert intent["amount"]["total"] == "8.47"
    assert intent["merchant"] == {
        "name": "Example Sticker Shop",
        "url": "https://shop.example.com",
        "countryCode": "US",
    }
    assert fake.paid_with == [intent_id]
    d = decided(c)
    assert (d["outcome"], d["order_id"], d["total_cents"], d["real"]) == (
        "bought",
        "#1001",
        847,
        True,
    )
    assert [(r["amount_cents"], r["real"]) for r in w.book.view()["spending"]] == [(847, True)]
    assert c.real_store.client.order_intent_id is None  # an approval pays for one purchase


def test_buy_without_an_approval_pays_nothing():
    w = wallet(real=True)
    c, fake = chat(w)
    buy(c, approve=False)
    assert fake.payments == [] and decided(c)["outcome"] == "not_bought"
    assert "no payment approval" in decided(c)["reason"]
    assert fake.cancelled == ["run-1"]


def test_the_banks_check_happens_on_the_page_before_paying():
    account = FakeCrossmintAccount(needs="verify", verified_on_read=False)
    w = wallet(real=True, account=account)
    c, fake = chat(w)
    open_offer(c)
    step = c.authorize(c.offer.id)
    assert step["status"] == "verify"
    assert step["order_intent"]["verificationConfig"]["publicApiKey"] == "pk-test-public"
    assert c.approval_status(c.offer.id)["status"] == "verify"  # not done yet
    account.verified_on_read = True  # the user finished the bank's check on the page
    assert c.approval_status(c.offer.id)["status"] == "ready"
    click(c)
    assert decided(c)["outcome"] == "bought" and len(fake.payments) == 1


def test_buy_before_the_banks_check_is_done_pays_nothing():
    account = FakeCrossmintAccount(needs="verify", verified_on_read=False)
    w = wallet(real=True, account=account)
    c, fake = chat(w)
    open_offer(c)
    c.authorize(c.offer.id)
    click(c)
    assert fake.payments == [] and "hasn't approved" in decided(c)["reason"]
    assert account.cancelled_intents  # the unused approval was withdrawn


def test_a_security_code_step_names_the_card_for_the_page():
    w = wallet(real=True, account=FakeCrossmintAccount(needs="cvc"))
    c, _ = chat(w)
    open_offer(c)
    step = c.authorize(c.offer.id)
    assert step["status"] == "cvc" and step["payment_method_id"] == w.state().payment_method_id


def test_a_double_click_makes_one_approval():
    w = wallet(real=True)
    c, _ = chat(w)
    open_offer(c)
    c.authorize(c.offer.id)
    c.authorize(c.offer.id)
    assert len(account_of(w).intents) == 1


def test_the_caps_apply_before_any_approval():
    w = wallet(real=True)
    w.set_caps(800, 5_000)
    start = ["real_store_start", {**START[1], "max_total_cents": 800}]
    c, fake = chat(w, steps=[[start], [OFFER], "Done."])
    open_offer(c)  # the store's total ($8.47) comes back over the $8 cap
    with pytest.raises(ServiceError, match="cap"):
        c.authorize(c.offer.id)
    assert account_of(w).intents == {}
    click(c)  # and a click anyway pays nothing
    assert fake.payments == []


def test_your_rules_apply_before_any_approval():
    w = wallet(real=True)
    w.book.change({"kind": "set_category", "category": "household", "budget_cents": 500})
    c, fake = chat(w)
    open_offer(c)
    with pytest.raises(ServiceError, match="household budget"):
        c.authorize(c.offer.id)
    assert account_of(w).intents == {}
    click(c)
    assert fake.payments == []


def test_not_now_withdraws_the_approval_and_cancels_the_checkout():
    w = wallet(real=True)
    c, fake = chat(w)
    open_offer(c)
    c.authorize(c.offer.id)
    click(c, yes=False)
    assert fake.payments == [] and fake.cancelled == ["run-1"]
    assert account_of(w).cancelled_intents == list(account_of(w).intents)


def test_a_message_sent_while_approving_withdraws_the_approval():
    w = wallet(real=True)
    c, _ = chat(w, steps=[[START], [OFFER], "Okay."])
    open_offer(c)
    c.authorize(c.offer.id)
    c.send("actually, never mind")
    wait(lambda: c.status in ("idle", "error"))
    assert account_of(w).cancelled_intents == list(account_of(w).intents)


def test_an_approval_for_another_total_or_card_pays_nothing():
    w = wallet(real=True)
    c, fake = chat(w)
    open_offer(c)
    c.authorize(c.offer.id)
    (intent,) = account_of(w).intents.values()
    intent["amount"] = {**intent["amount"], "total": "19.99", "available": "19.99"}
    click(c)
    assert fake.payments == [] and "doesn't match" in decided(c)["reason"]

    w2 = wallet(real=True)
    c2, fake2 = chat(w2)
    open_offer(c2)
    c2.authorize(c2.offer.id)
    w2.save_card(account_of(w2).add_card("visa", "1111"), "Visa ending 1111")
    w2.set_real(True)
    click(c2)
    assert fake2.payments == [] and "another card" in decided(c2)["reason"]


def test_an_approval_is_only_for_a_real_stores_card():
    w = wallet(real=True)
    steps = [[["apparel_search", {"query": "jacket"}]], "Here are some."]
    c, _ = chat(w, steps=steps)
    with pytest.raises(ValueError):
        c.authorize("offer-1")


def test_an_unknown_outcome_pauses_real_purchases_and_counts_as_spent():
    w = wallet(real=True)
    fake = FakeCrossmint(after_payment={"runId": "run-1", "status": "running"})
    c, _ = chat(w, fake)
    c.real_store.timeout_seconds = 0.0
    buy(c)
    assert decided(c)["outcome"] == "unconfirmed"
    assert w.view()["paused"] and not w.real_enabled()
    assert w.real_spent_this_month() == 847
    assert account_of(w).cancelled_intents == []  # it may have been used: left alone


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
    c, _ = chat(w, chats_dir=tmp_path)
    buy(c)
    seen = json.dumps(c.state()) + json.dumps(c.agent.history, default=str)
    seen += (tmp_path / "t.json").read_text()
    intent_id = next(iter(account_of(w).intents))
    for secret in ("jwt-secret-signature", intent_id, w.state().buyer_profile_id):
        assert secret not in seen


def test_the_chat_ships_to_the_wallet_address_and_the_card_shows_the_budget():
    w = wallet(address=False)
    palo_alto = {"line1": "1755 University Ave", "city": "Palo Alto", "postal_code": "94301"}
    w.save_address({**ADDRESS, **palo_alto})
    titled = ["offer_purchase", {"merchant": "crossmint", "quote_id": "run-1", "title": "Stickers"}]
    c, _ = chat(w, steps=[[START], [titled], "Done."])
    open_offer(c)
    assert c.memory.state.addresses["home"].line1 == "1755 University Ave"
    first = next(m for m in c.agent.history if m["role"] == "user")
    assert "Ship to: Kevin Stephen, 1755 University Ave, Palo Alto, CA 94301" in str(first)
    offer = c.offer
    assert offer.title == "Stickers" and offer.ship_to.startswith("Kevin Stephen, 1755")
    assert (offer.budget_cents, offer.budget_spent_cents) == (20_000, 0)  # household, starter
    assert offer.budget_period == "this month"


def test_without_crossmint_the_chat_has_no_real_store():
    w = Wallet(book(), env={}, clock=lambda: NOW)
    c = ChatSession("t", Oracle([]).model(), w.book, clock=lambda: NOW, wallet=w)
    assert c.real_store is None and "real_store_start" not in c.toolbox.tools
    assert "propose_shipping_address" in c.toolbox.tools  # Wallet still holds the address


# --- Shipping address from chat (user-approved) ---------------------------------------------

NEW_STREET = {
    "line1": "2225 Amwell Road",
    "city": "Somerset",
    "state": "NJ",
    "postal_code": "08873",
}
PROPOSE_ADDR = ["propose_shipping_address", NEW_STREET]


def tool_result(chat: ChatSession, fragment: str) -> dict[str, Any]:
    for message in reversed(chat.agent.history):
        if message["role"] == "user" and isinstance(message["content"], list):
            for block in message["content"]:
                if block.get("type") == "tool_result" and fragment in block["content"]:
                    return json.loads(block["content"])
    raise AssertionError(f"no tool result with {fragment!r}")


def test_confirming_an_address_card_updates_the_wallet_and_memory_home():
    w = wallet()
    w.save_address({**ADDRESS, "line1": "1755 University Ave", "city": "Palo Alto", "postal_code": "94301"})
    c, fake = chat(w, steps=[[PROPOSE_ADDR], "Address updated. Save it in memory too?"])
    # An open Crossmint checkout from before must be cancelled when the address changes.
    assert c.real_store is not None
    c.real_store.start(URL, "One sticker pack", 2000, "household")
    assert any(r.status == "awaiting_input" for r in c.real_store.state.runs.values())
    c.send("Change the shipping address to: 2225 Amwell Road, Somerset, NJ 08873")
    wait(lambda: c.pending is not None and c.pending.get("kind") == "address")
    pending = c.pending
    assert pending["old_ship_to"].startswith("Kevin Stephen, 1755 University Ave")
    assert "2225 Amwell Road" in pending["new_ship_to"] and "Somerset" in pending["new_ship_to"]
    proposed = [e for e in c.world.bus.log if e.topic == "address.change_proposed"]
    assert len(proposed) == 1 and proposed[0].payload["id"] == pending["quote_id"]
    assert not c.reply(True, "addr-99")
    assert c.reply(True, pending["quote_id"])
    wait(lambda: c.status == "idle")
    assert w.state().address["line1"] == "2225 Amwell Road"
    assert w.state().address["city"] == "Somerset" and w.state().address["postal_code"] == "08873"
    assert c.memory.state.addresses["home"].line1 == "2225 Amwell Road"
    profile = next(iter(account_of(w).profiles.values()))
    assert profile["shipping"]["addressLines"] == ["2225 Amwell Road"]
    assert profile["shipping"]["locality"] == "Somerset"
    assert all(r.status == "cancelled" for r in c.real_store.state.runs.values())
    assert fake.cancelled  # Crossmint was told to cancel the open run
    decided = [e.payload for e in c.world.bus.log if e.topic == "address.change_decided"]
    assert len(decided) == 1 and decided[0]["outcome"] == "confirmed"
    assert decided[0]["old_ship_to"] == pending["old_ship_to"]
    assert decided[0]["new_ship_to"] == w.state().ship_to
    result = tool_result(c, '"status": "confirmed"')
    assert result["status"] == "confirmed" and "memory" in result["hint"].lower()
    assert "checkout" in result["hint"].lower() or "quote" in result["hint"].lower()


def test_declining_an_address_card_leaves_the_wallet_unchanged():
    w = wallet()
    before = w.state().ship_to
    c, _ = chat(w, steps=[[PROPOSE_ADDR], "Okay, keeping the current address."])
    c.send("Change shipping to 2225 Amwell Road, Somerset, NJ 08873")
    wait(lambda: c.pending is not None and c.pending.get("kind") == "address")
    assert c.reply(False, c.pending["quote_id"])
    wait(lambda: c.status == "idle")
    assert w.state().ship_to == before
    assert tool_result(c, "declined")["status"] == "declined"
    assert [e.payload["outcome"] for e in c.world.bus.log if e.topic == "address.change_decided"] == [
        "declined"
    ]


def test_typing_while_an_address_card_is_open_declines_it():
    w = wallet()
    before = dict(w.state().address)
    c, _ = chat(w, steps=[[PROPOSE_ADDR], "Got it — never mind."])
    c.send("Please change my address")
    wait(lambda: c.pending is not None and c.pending.get("kind") == "address")
    c.send("Actually keep Palo Alto")
    wait(lambda: c.status == "idle")
    assert w.state().address == before
    assert tool_result(c, "declined")["status"] == "declined"


def test_a_bad_proposed_address_is_refused_before_any_card():
    w = wallet()
    c, _ = chat(w, steps=[])
    out = c.toolbox.call(
        "propose_shipping_address",
        {**NEW_STREET, "state": "New Jersey", "postal_code": "8873"},
    )
    assert out.is_error and w.state().address["line1"] == ADDRESS["line1"]


def test_propose_shipping_address_is_not_a_silent_write():
    """The tool only proposes; Confirm is required. Mirrors offer_purchase safety."""
    w = wallet()
    c, _ = chat(w, steps=[[PROPOSE_ADDR], "Waiting on you."], offer_timeout=0.15)
    c.send("Change address to Amwell Road")
    wait(lambda: c.status == "idle")
    assert w.state().address["line1"] == ADDRESS["line1"]  # never saved
    assert tool_result(c, "no_answer")["status"] == "no_answer"


# --- Found in review: one decision at the click, and money that may have moved -------------


class Hooked(FakeCrossmint):
    """A fake whose reads and payments can run a hook, to act in the gap before paying."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.on_read = None
        self.on_pay = None

    def read(self, run_id: str) -> dict[str, Any]:
        if self.on_read is not None:
            self.on_read()
        return super().read(run_id)

    def pay(self, run_id: str, request_id: str) -> None:
        if self.on_pay is not None:
            self.on_pay()
        super().pay(run_id, request_id)


def test_a_dry_run_card_never_pays_even_if_real_money_comes_on_before_the_click():
    w = wallet()
    c, fake = chat(w)
    open_offer(c)
    assert c.offer.real is False
    w.set_real(True)
    click(c)
    assert fake.payments == [] and decided(c)["outcome"] == "dry_run"


def test_real_money_turned_on_during_the_last_check_does_not_pay():
    w = wallet(real=True)
    fake = Hooked()
    c, _ = chat(w, fake)
    open_offer(c)
    c.authorize(c.offer.id)
    w.set_real(False)  # off at the click
    fake.on_read = lambda: w.set_real(True)  # back on while the total is re-read
    click(c)
    assert fake.payments == []


def test_real_money_turned_off_during_the_last_check_stops_the_payment():
    w = wallet(real=True)
    fake = Hooked()
    c, _ = chat(w, fake)
    open_offer(c)
    c.authorize(c.offer.id)
    fake.on_read = lambda: w.set_real(False)
    click(c)
    assert fake.payments == [] and decided(c)["outcome"] == "dry_run"


def test_signing_out_during_the_last_check_stops_the_payment():
    w = wallet(real=True)
    fake = Hooked()
    c, _ = chat(w, fake)
    open_offer(c)
    c.authorize(c.offer.id)
    fake.on_read = w.sign_out
    click(c)
    assert fake.payments == []


def test_an_overcharge_is_recorded_and_pauses_real_purchases():
    w = wallet(real=True)
    fake = FakeCrossmint()
    fake.after_payment = fake.receipt("19.99")
    c, _ = chat(w, fake)
    buy(c)
    assert w.real_spent_this_month() == 1_999
    assert w.view()["paused"] and "$19.99" in w.view()["pause_reason"]


def test_a_real_purchase_needs_a_known_budget_category():
    w = wallet(real=True)
    no_category = ["real_store_start", {**START[1], "category": ""}]
    c, fake = chat(w, steps=[[no_category], [OFFER], "Done."])
    open_offer(c)
    with pytest.raises(ServiceError, match="budget category"):
        c.authorize(c.offer.id)
    click(c)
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


def test_a_checkout_starts_with_the_address_on_file_then():
    w = wallet(address=False)
    c, fake = chat(w)  # opened before there was an address
    w.save_address(ADDRESS)
    open_offer(c)
    assert fake.started[0]["buyer_profile_id"] == w.state().buyer_profile_id


def test_an_approval_for_another_store_pays_nothing():
    w = wallet(real=True)
    c, fake = chat(w)
    open_offer(c)
    c.authorize(c.offer.id)
    (intent,) = account_of(w).intents.values()
    intent["merchant"] = {**intent["merchant"], "name": "Some Other Shop"}
    click(c)
    assert fake.payments == [] and "another store" in decided(c)["reason"]


def test_signing_out_withdraws_approvals_not_yet_used():
    w = wallet(real=True)
    c, _ = chat(w)
    open_offer(c)
    c.authorize(c.offer.id)
    w.sign_out()
    assert account_of(w).cancelled_intents == list(account_of(w).intents)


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
    assert offer["detail"] == "Example Sticker Shop · shop.example.com"
    assert offer["link"] == URL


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
def server(tmp_path, monkeypatch):
    account = FakeCrossmintAccount()
    console = Console(runs_dir=tmp_path, crossmint_account=account)
    httpd = make_server(console, port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", console, account
    httpd.shutdown()


def set_up_over_http(base: str, account: FakeCrossmintAccount) -> dict[str, Any]:
    assert call(f"{base}/api/wallet/session", {"jwt": token(), "email": "k@example.com"})[0] == 200
    status, v = call(
        f"{base}/api/wallet/card",
        {"payment_method_id": account.add_card(), "label": "Visa ending 4242"},
    )
    assert status == 200 and v["card"]["ready"]
    status, v = call(f"{base}/api/wallet/address", ADDRESS)
    assert status == 200 and v["ready"]
    return v


def test_the_page_signs_in_adds_a_card_and_an_address_and_turns_real_money_on(server):
    base, _, account = server
    set_up_over_http(base, account)
    status, v = call(f"{base}/api/wallet/real", {"on": True})
    assert status == 200 and v["real_money"]
    status, v = call(f"{base}/api/wallet/pause", {"paused": True})
    assert v["paused"] and not v["real_money"]
    status, v = call(
        f"{base}/api/wallet/caps", {"per_purchase_cents": 1_000, "monthly_cents": 3_000}
    )
    assert (v["per_purchase_cap_cents"], v["monthly_cap_cents"]) == (1_000, 3_000)
    status, v = call(f"{base}/api/wallet/signout", {})
    assert not v["signed_in"] and not v["real_money"]
    assert "jwt-secret" not in json.dumps(call(f"{base}/api/wallet")[1])


def test_bad_wallet_requests_are_refused(server):
    base, _, account = server
    assert call(f"{base}/api/wallet/real", {"on": "yes"})[0] == 400
    assert call(f"{base}/api/wallet/real", {"on": True})[0] == 400  # nothing set up yet
    assert call(f"{base}/api/wallet/caps", {"per_purchase_cents": "lots"})[0] == 400
    assert call(f"{base}/api/wallet/nope", {})[0] == 404
    assert call(f"{base}/api/wallet/session", {"jwt": "x"})[0] == 400
    status, body = call(f"{base}/api/wallet/card", {"payment_method_id": account.add_card()})
    assert status == 400 and "signed out" in body["error"]


def test_other_websites_cannot_sign_in_or_turn_on_real_money(server):
    base, _, account = server
    set_up_over_http(base, account)
    evil = {"Origin": "http://evil.example"}
    assert call(f"{base}/api/wallet/real", {"on": True}, evil)[0] == 403
    assert call(f"{base}/api/wallet/session", {"jwt": token("attacker")}, evil)[0] == 403
    assert not call(f"{base}/api/wallet")[1]["real_money"]


def test_the_card_check_makes_and_withdraws_a_dollar_approval(server):
    base, _, account = server
    set_up_over_http(base, account)
    status, check = call(f"{base}/api/wallet/check", {})
    assert status == 200 and check["status"] == "ready"
    assert account.intents[check["id"]]["amount"]["total"] == "1.00"
    assert call(f"{base}/api/wallet/check/{check['id']}")[1]["status"] == "ready"
    assert call(f"{base}/api/wallet/check/{check['id']}/done", {})[0] == 200
    assert account.cancelled_intents == [check["id"]]
    assert call(f"{base}/api/wallet/check/{check['id']}")[0] == 404  # only its own, once
    assert call(f"{base}/api/wallet/check/oi-999")[0] == 404


def test_the_page_gets_public_keys_only_when_set_up(tmp_path, monkeypatch):
    monkeypatch.delenv("CROSSMINT_CLIENT_API_KEY", raising=False)
    monkeypatch.delenv("STYTCH_PUBLIC_TOKEN", raising=False)
    console = Console(runs_dir=tmp_path)
    assert console.wallet_config()["crossmint_client_key"] == ""
    monkeypatch.setenv("CROSSMINT_CLIENT_API_KEY", "ck_staging_public")
    monkeypatch.setenv("STYTCH_PUBLIC_TOKEN", "public-token-test-public")
    config = Console(runs_dir=tmp_path).wallet_config()
    assert config["crossmint_client_key"] == "ck_staging_public"
    assert (config["environment"], config["configured"]) == ("staging", True)


def test_the_wallet_bundle_is_served(server):
    base = server[0]
    with urllib.request.urlopen(f"{base}/static/wallet.js") as response:
        assert response.headers["Content-Type"].startswith("text/javascript")
        assert b"StewardWallet" in response.read()
    assert call(f"{base}/static/other.js")[0] == 404
