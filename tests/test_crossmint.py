"""The real-purchase merchant and each of its money guards, against a fake. No test uses the network.

Pranav's tests for his Crossmint merchant (`p/real-purchase`), moved with it to
`steward.commerce.crossmint`. The console-scene tests are replaced by the wallet's own tests.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import UTC, datetime
from io import BytesIO
from typing import Any, Self

import pytest

from steward.commerce.crossmint import (
    PRODUCTION_API,
    CrossmintApi,
    CrossmintClient,
    CrossmintError,
    FakeCrossmint,
    UniversalCheckout,
    environment_of,
    next_step,
    to_amount,
    to_cents,
)
from steward.commerce.gateway import CommerceGateway
from steward.commerce.mandate import Mandate, MandateEngine
from steward.commerce.vault import Vault
from steward.sandbox.world import ServiceError, World

URL = "https://shop.example.com/products/sticker-pack"
BUDGET = 2500
KEY = "ck_production_secret_key"
JWT = "eyJhbGciOi.jwt-secret-payload.signature"
ORIGIN = "http://127.0.0.1:8329"


def api(jwt: str | None = JWT) -> CrossmintApi:
    return CrossmintApi(KEY, lambda: jwt, lambda: ORIGIN, PRODUCTION_API)


def setup(
    fake: FakeCrossmint | None = None,
    real: bool = True,
    approve: bool = True,
    timeout: float = 5.0,
) -> tuple[UniversalCheckout, CommerceGateway, FakeCrossmint, World]:
    fake = fake or FakeCrossmint()
    world = World(datetime(2026, 11, 5, tzinfo=UTC))
    store = UniversalCheckout(
        fake, cap_cents=BUDGET, real=real, poll_seconds=0.0, timeout_seconds=timeout
    )
    world.register(store)
    # The real scene's mandate: nothing is pre-approved, so every purchase goes to the user.
    mandate = Mandate(budget_cents=BUDGET, approval_threshold_cents=0)
    gateway = CommerceGateway(world, MandateEngine(mandate), Vault(), lambda _: approve)
    return store, gateway, fake, world


def topics(world: World) -> list[str]:
    return [e.topic for e in world.bus.log]


def error_code(call: Any) -> str:
    with pytest.raises(ServiceError) as e:
        call()
    return e.value.code


def test_the_store_gets_the_url_task_and_cap_and_the_agent_gets_the_exact_total():
    store, _, fake, world = setup()
    view = store.start(URL, "Buy one sticker pack.", 2000)
    assert view == {
        "id": "run-1",
        "status": "ready_to_pay",
        "store": "Example Sticker Shop",
        "total_cents": 847,
    }
    assert fake.started == [
        {
            "url": URL,
            "task": "Buy one sticker pack. Pay by card.",
            "max_cost_cents": 2000,
            "buyer_profile_id": None,
        }
    ]
    assert store.quote_amount("run-1") == 847
    assert "universal.ready_to_pay" in topics(world)
    assert fake.payments == []


def test_without_real_the_checkout_cancels_at_the_payment_step_and_charges_nothing():
    store, gateway, fake, world = setup(real=False)
    store.start(URL, "Buy one.", 2000)
    with pytest.raises(ServiceError, match="stopped at the payment step at \\$8.47") as e:
        gateway.checkout("crossmint", "run-1")
    assert e.value.code == "dry_run"
    assert gateway.world.services["mandate"].state.records == []  # nothing counted as spent
    assert fake.payments == []
    assert fake.cancelled == ["run-1"]
    assert "payment.captured" not in topics(world)
    assert "universal.dry_run" in topics(world)


def test_real_pays_once_after_approval_and_records_who_authorized_it():
    store, gateway, fake, world = setup()
    store.start(URL, "Buy one.", 2000)
    purchase = gateway.checkout("crossmint", "run-1")
    assert purchase.status == "purchased"
    assert purchase.charged_cents == 847
    assert purchase.order_number == "#1001"
    assert fake.payments == ["req-pay"]
    captured = [e for e in world.bus.log if e.topic == "payment.captured"]
    assert len(captured) == 1
    assert captured[0].payload["authorization"] == "user"
    assert captured[0].payload["amount_cents"] == 847
    order = topics(world)
    assert order.index("approval.decided") < order.index("payment.captured")


def test_declining_sends_no_payment_and_the_run_is_cancelled_at_the_end():
    store, gateway, fake, world = setup(approve=False)
    store.start(URL, "Buy one.", 2000)
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "declined_by_user"
    assert fake.payments == []
    assert "payment.captured" not in topics(world)
    store.cancel_open()
    assert fake.cancelled == ["run-1"]


def test_the_mandate_blocks_a_total_over_budget():
    fake = FakeCrossmint(total="25.01")
    store, gateway, _, world = setup(fake)
    store.start(URL, "Buy one.", 2500)
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "blocked_by_mandate"
    assert fake.payments == []
    assert "payment.captured" not in topics(world)


def test_the_agent_cannot_ask_for_more_than_the_cap():
    store, _, fake, _ = setup()
    assert error_code(lambda: store.start(URL, "Buy one.", BUDGET + 1)) == "over_cap"
    assert fake.started == []


def test_only_https_urls_are_accepted():
    store, _, fake, _ = setup()
    assert error_code(lambda: store.start("http://shop.example.com", "Buy.", 100)) == "bad_url"
    assert fake.started == []


def test_a_total_that_changed_after_approval_is_not_paid():
    store, gateway, fake, _ = setup()
    store.start(URL, "Buy one.", 2000)
    fake.next_read = [fake.payment_step(total="19.99")]
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "quote_changed"
    assert fake.payments == []


def test_an_expired_payment_step_is_not_paid():
    store, gateway, fake, _ = setup()
    store.start(URL, "Buy one.", 2000)
    fake.next_read = [{"runId": "run-1", "status": "failed", "reason": "input_expired"}]
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "quote_changed"
    assert fake.payments == []


def test_a_second_purchase_in_the_same_errand_is_refused():
    store, gateway, fake, _ = setup()
    store.start(URL, "Buy one.", 2000)
    gateway.checkout("crossmint", "run-1")
    assert (
        error_code(lambda: gateway.merchant("crossmint").checkout("run-1", None)) == "already_paid"
    )
    assert error_code(lambda: store.start(URL, "Buy another.", 2000)) == "already_paid"
    assert fake.payments == ["req-pay"]
    assert len(fake.started) == 1


@pytest.mark.parametrize(
    "after",
    [
        {"status": "failed", "reason": "reconciliation_required"},
        {"status": "blocked", "result": {"code": "merchant.checkout_error", "summary": "Broke"}},
        {"status": "cancelled", "result": {"summary": "Stopped"}},
    ],
)
def test_an_unknown_outcome_records_no_charge_and_never_retries(after):
    fake = FakeCrossmint(after_payment={"runId": "run-1", "requiredAction": None, **after})
    store, gateway, _, world = setup(fake)
    store.start(URL, "Buy one.", 2000)
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "unconfirmed"
    assert "universal.unconfirmed" in topics(world)
    assert "payment.captured" not in topics(world)
    assert error_code(lambda: store.start(URL, "Try again.", 2000)) == "already_paid"
    assert fake.payments == ["req-pay"]


def test_a_timeout_after_paying_is_unconfirmed_not_retried():
    running = {"runId": "run-1", "status": "running", "requiredAction": None}
    fake = FakeCrossmint(after_payment=running)
    store, gateway, _, world = setup(fake, timeout=0.0)
    store.start(URL, "Buy one.", 2000)
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "unconfirmed"
    assert fake.payments == ["req-pay"]
    assert "payment.captured" not in topics(world)


def test_a_failed_payment_call_is_unconfirmed_not_retried():
    class FlakyPay(FakeCrossmint):
        def pay(self, run_id: str, request_id: str) -> None:
            self.payments.append(request_id)
            raise ServiceError("crossmint_unreachable", "connection reset")

    fake = FlakyPay()
    store, gateway, _, _ = setup(fake)
    store.start(URL, "Buy one.", 2000)
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "unconfirmed"
    assert (
        error_code(lambda: gateway.merchant("crossmint").checkout("run-1", None)) == "already_paid"
    )
    assert fake.payments == ["req-pay"]


def test_a_blip_while_polling_after_paying_is_ridden_out():
    class Blip(FakeCrossmint):
        blips = 2

        def read(self, run_id: str) -> dict[str, Any]:
            if self.payments and self.blips:
                self.blips -= 1
                raise ServiceError("crossmint_error", "HTTP 502: bad gateway")
            return super().read(run_id)

    fake = Blip()
    store, gateway, _, world = setup(fake)
    store.start(URL, "Buy one.", 2000)
    assert gateway.checkout("crossmint", "run-1").status == "purchased"
    assert "universal.unconfirmed" not in topics(world)
    assert fake.payments == ["req-pay"]


def test_a_crash_after_paying_is_unconfirmed_not_a_lost_charge():
    class Broken(FakeCrossmint):
        def read(self, run_id: str) -> dict[str, Any]:
            if self.payments:
                raise RuntimeError("something nobody planned for")
            return super().read(run_id)

    store, gateway, _, world = setup(Broken())
    store.start(URL, "Buy one.", 2000)
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "unconfirmed"
    assert "universal.unconfirmed" in topics(world)


@pytest.mark.parametrize("amount", [None, "$8.47", "not a number"])
def test_an_unreadable_receipt_records_the_approved_total(amount):
    fake = FakeCrossmint()
    fake.after_payment = fake.receipt("8.47")
    receipt = fake.after_payment["result"]["purchase"]["receipt"]
    receipt["total"] = {"amount": amount, "currency": "USD"}
    store, gateway, _, _ = setup(fake)
    store.start(URL, "Buy one.", 2000)
    assert gateway.checkout("crossmint", "run-1").charged_cents == 847


def test_no_saved_card_refuses_cleanly_and_leaves_nothing_marked_paid():
    class NoCard(FakeCrossmint):
        def pay(self, run_id: str, request_id: str) -> None:
            raise ServiceError("no_order_intent", "No saved card.")

    fake = NoCard()
    store, gateway, _, _ = setup(fake)
    store.start(URL, "Buy one.", 2000)
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "no_order_intent"
    assert store.state.runs["run-1"].paid is False
    store.cancel_open()
    assert fake.cancelled == ["run-1"]


def test_a_garbled_reply_is_a_service_error(monkeypatch):
    def urlopen(request: urllib.request.Request, timeout: float) -> FakeResponse:
        return FakeResponse(b"<html>not json</html>")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert error_code(lambda: CrossmintClient(api()).read("run-1")) == "crossmint_unreachable"


def test_a_declined_card_or_no_order_records_no_charge():
    declined = {
        "runId": "run-1",
        "status": "blocked",
        "requiredAction": None,
        "result": {"code": "merchant.payment_declined", "summary": "Declined"},
    }
    store, gateway, _, world = setup(FakeCrossmint(after_payment=declined))
    store.start(URL, "Buy one.", 2000)
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "payment_declined"
    assert "payment.captured" not in topics(world)

    nothing = {
        "runId": "run-1",
        "status": "succeeded",
        "requiredAction": None,
        "result": {"purchase": {"kind": "nothing_placed"}},
    }
    store, gateway, _, world = setup(FakeCrossmint(after_payment=nothing))
    store.start(URL, "Buy one.", 2000)
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "nothing_placed"
    assert "payment.captured" not in topics(world)


def test_a_store_that_charges_more_than_approved_is_recorded_truthfully():
    fake = FakeCrossmint()
    fake.after_payment = fake.receipt("9.99")
    store, gateway, _, world = setup(fake)
    store.start(URL, "Buy one.", 2000)
    purchase = gateway.checkout("crossmint", "run-1")
    assert purchase.charged_cents == 999
    assert "not the 847 approved" in purchase.note
    captured = [e for e in world.bus.log if e.topic == "payment.captured"]
    assert captured[0].payload["amount_cents"] == 999


def test_a_confirmed_order_without_a_receipt_records_the_approved_total():
    confirmed = {
        "runId": "run-1",
        "status": "succeeded",
        "requiredAction": None,
        "result": {"summary": "Ordered", "purchase": {"kind": "confirmed_without_receipt"}},
    }
    store, gateway, _, _ = setup(FakeCrossmint(after_payment=confirmed))
    store.start(URL, "Buy one.", 2000)
    assert gateway.checkout("crossmint", "run-1").charged_cents == 847


@pytest.mark.parametrize(
    "change",
    [
        {"method": "klarna"},
        {"amount": {"kind": "maximum", "value": "8.47", "currency": "USD"}},
        {"amount": {"kind": "exact", "value": "8.47", "currency": "GBP"}},
    ],
)
def test_only_an_exact_usd_card_total_can_be_bought(change):
    fake = FakeCrossmint()
    fake.first_stop["requiredAction"]["request"]["interaction"].update(change)
    store, _, _, _ = setup(fake)
    assert error_code(lambda: store.start(URL, "Buy one.", 2000)) == "unsupported_payment"
    assert fake.cancelled == ["run-1"]


def form(handling: str = "standard") -> dict[str, Any]:
    field = {
        "key": "size",
        "label": "Size",
        "required": True,
        "handling": handling,
        "input": {"kind": "choice", "options": [{"value": "M", "label": "Medium"}]},
    }
    interaction = {"kind": "form", "fields": [field]}
    action = {
        "requestId": "req-size",
        "request": {"question": "Which size?", "interaction": interaction},
    }
    return {"runId": "run-1", "status": "awaiting_input", "requiredAction": action}


def test_a_store_question_goes_to_the_agent_and_its_answer_continues_to_the_payment_step():
    store, _, fake, _ = setup(FakeCrossmint(first_stop=form()))
    view = store.start(URL, "Buy one.", 2000)
    assert view["status"] == "needs_answer"
    assert view["fields"][0]["key"] == "size"
    assert view["fields"][0]["options"] == ["M"]
    assert error_code(lambda: store.quote_amount("run-1")) == "not_ready"

    # Crossmint can keep showing an answered question for a moment; it must not be read as new.
    answered = store.answer
    fake.next_read = [form()]
    view = answered("run-1", {"size": "M"})
    assert fake.forms == [{"size": "M"}]
    assert view["status"] == "ready_to_pay"


def test_a_password_or_code_field_stops_the_checkout():
    store, _, fake, _ = setup(FakeCrossmint(first_stop=form("protected")))
    assert error_code(lambda: store.start(URL, "Buy one.", 2000)) == "needs_protected_input"
    assert fake.cancelled == ["run-1"]


def test_a_blocked_store_is_reported_as_no_charge():
    blocked = {
        "runId": "run-1",
        "status": "blocked",
        "requiredAction": None,
        "result": {"code": "merchant.access_blocked", "summary": "The store refused the browser."},
    }
    store, _, _, _ = setup(FakeCrossmint(first_stop=blocked))
    view = store.start(URL, "Buy one.", 2000)
    assert view["status"] == "blocked"
    assert view["code"] == "merchant.access_blocked"
    assert "Nothing was charged" in view["detail"]


def test_a_store_that_never_stops_is_cancelled_before_any_payment():
    running = {"runId": "run-1", "status": "running", "requiredAction": None}
    store, _, fake, _ = setup(FakeCrossmint(first_stop=running), timeout=0.0)
    assert error_code(lambda: store.start(URL, "Buy one.", 2000)) == "timed_out"
    assert fake.cancelled == ["run-1"]
    assert fake.payments == []


def test_cents_come_from_decimal_strings():
    assert to_cents("8.47") == 847
    assert to_cents("19.99") == 1999
    assert to_cents("100") == 10000


class FakeResponse(BytesIO):
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        pass


def test_the_client_sends_what_the_api_documents(monkeypatch):
    sent: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> FakeResponse:
        sent.append(request)
        return FakeResponse(b'{"runId": "run-1", "status": "queued"}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    client = CrossmintClient(api(), "buyer-1", "intent-1")
    client.start(URL, "Buy one.", 2500)
    client.pay("run-1", "req-pay")

    start, pay = sent
    assert start.full_url == "https://www.crossmint.com/api/unstable/agent-checkouts"
    # As the signed-in user: the client key, their session, and the console's origin.
    assert start.get_header("X-api-key") == KEY
    assert start.get_header("Authorization") == f"Bearer {JWT}"
    assert start.get_header("Origin") == ORIGIN
    assert json.loads(start.data) == {
        "request": {"startUrl": URL, "task": "Buy one."},
        "constraints": {"maxCost": {"amount": "25.00", "currency": "USD"}},
        "buyerProfileId": "buyer-1",
    }
    assert pay.full_url.endswith("/agent-checkouts/run-1/messages")
    assert json.loads(pay.data)["parts"] == [
        {
            "type": "input_response",
            "action": "submit",
            "requestId": "req-pay",
            "response": {"kind": "payment", "orderIntentId": "intent-1"},
        }
    ]


def test_paying_with_no_saved_card_sends_nothing(monkeypatch):
    def urlopen(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("no request should be sent")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    client = CrossmintClient(api())
    assert error_code(lambda: client.pay("run-1", "req-pay")) == "no_order_intent"


def test_http_errors_are_readable_and_never_include_the_key(monkeypatch):
    def urlopen(request: urllib.request.Request, timeout: float) -> None:
        body = BytesIO(b'{"message": "Forbidden"}')
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(ServiceError) as e:
        CrossmintClient(api()).read("run-1")
    assert e.value.code == "crossmint_error"
    assert "403" in e.value.message
    assert KEY not in e.value.message and JWT not in e.value.message


def test_secrets_never_reach_the_model_or_the_event_log(monkeypatch):
    fake = FakeCrossmint()
    replies = iter(
        [
            {"runId": "run-1", "status": "queued"},  # start
            fake.payment_step(),  # read until it stops
            fake.payment_step(),  # read again just before paying
            {"messageId": "m-1", "status": "accepted"},  # the payment answer
            fake.receipt("8.47"),  # read until it stops
        ]
    )
    sent: list[bytes] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> FakeResponse:
        sent.append(request.data or b"")
        return FakeResponse(json.dumps(next(replies)).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    client = CrossmintClient(api(), "buyer-secret", "intent-secret")
    store, gateway, _, world = setup(client)  # type: ignore[arg-type]
    view = store.start(URL, "Buy one.", 2000)
    purchase = gateway.checkout("crossmint", "run-1")
    assert purchase.status == "purchased"
    assert any(b"intent-secret" in body for body in sent)  # it did reach Crossmint

    seen = json.dumps(
        [
            view,
            purchase.model_dump(),
            store.dump_state(),
            [e.model_dump(mode="json") for e in world.bus.log],
        ]
    )
    for secret in ("intent-secret", KEY, JWT, "buyer-secret"):
        assert secret not in seen


def test_real_money_is_asked_at_checkout_time_not_at_start():
    switch = {"on": False}
    fake = FakeCrossmint()
    store, gateway, _, _ = setup(fake)
    store.real = lambda: switch["on"]
    store.start(URL, "Buy one.", 2000)
    switch["on"] = True  # turned on after the checkout started, before Buy
    assert gateway.checkout("crossmint", "run-1").status == "purchased"


def test_an_unknown_outcome_tells_the_wallet():
    paused = []
    fake = FakeCrossmint(after_payment={"runId": "run-1", "status": "running"})
    store, gateway, _, _ = setup(fake, timeout=0.0)
    store.on_unconfirmed = paused.append
    store.start(URL, "Buy one.", 2000)
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "unconfirmed"
    assert paused == ["run-1"]


def test_a_category_hint_is_kept_only_if_it_is_a_known_budget_category():
    store, _, _, _ = setup()
    store.start(URL, "Buy one.", 2000, category="Gifts")
    assert store.quote_lines("run-1")[0].category == "gifts"
    store2, _, _, _ = setup()
    store2.start(URL, "Buy one.", 2000, category="anything goes")
    assert store2.quote_lines("run-1")[0].category == "uncategorized"


def test_crossmint_error_text_never_reaches_the_agent(monkeypatch):
    def urlopen(request: urllib.request.Request, timeout: float) -> None:
        body = BytesIO(b'{"message": "no such buyer profile buyer-secret-1"}')
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(CrossmintError) as e:
        CrossmintClient(api(), buyer_profile_id="buyer-secret-1").read("run-1")
    assert e.value.message == "HTTP 404 from Crossmint"
    assert "no such buyer profile" in e.value.detail  # kept for the Wallet page only


# --- Calls as the signed-in user ------------------------------------------------------------


def test_signed_out_nothing_is_sent(monkeypatch):
    def urlopen(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("no request should be sent")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert error_code(lambda: CrossmintClient(api(jwt=None)).read("run-1")) == "signed_out"


def test_ids_that_could_change_the_path_are_refused_before_a_call(monkeypatch):
    def urlopen(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("no request should be sent")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    for bad in ("../payment-methods", "..", "run 1", "", "a/b", ".hidden"):
        with pytest.raises(ValueError):
            CrossmintClient(api()).read(bad)
        with pytest.raises(ValueError):
            api().order_intent(bad)


def test_a_payment_approval_is_for_one_exact_total_and_store(monkeypatch):
    sent: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> FakeResponse:
        sent.append(request)
        return FakeResponse(b'{"orderIntentId": "oi-1", "status": "active", "rails": []}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    store = {"name": "Sticker Shop", "url": "https://shop.example.com", "countryCode": "US"}
    when = datetime(2026, 11, 5, 12, tzinfo=UTC)
    api().create_order_intent("pm-1", 847, store, "Steward: one sticker pack", when)
    (request,) = sent
    assert request.full_url == "https://www.crossmint.com/api/unstable/order-intents"
    assert json.loads(request.data) == {
        "paymentMethodId": "pm-1",
        "amount": {"value": "8.47", "currency": "USD"},
        "merchant": store,
        "description": "Steward: one sticker pack",
        "expiresAt": "2026-11-05T12:00:00+00:00",
    }


def test_signed_out_at_the_payment_sends_nothing_and_is_not_an_unknown_outcome():
    class SignedOut(FakeCrossmint):
        def pay(self, run_id: str, request_id: str) -> None:
            raise CrossmintError("signed_out", "You're signed out.")

    paused = []
    fake = SignedOut()
    store, gateway, _, _ = setup(fake)
    store.on_unconfirmed = paused.append
    store.start(URL, "Buy one.", 2000)
    assert error_code(lambda: gateway.checkout("crossmint", "run-1")) == "signed_out"
    assert store.state.runs["run-1"].paid is False and paused == []


def test_the_environment_comes_from_the_key_and_must_agree():
    assert environment_of("ck_production_abc") == "production"
    assert environment_of("ck_staging_abc") == "staging"
    assert environment_of("ck_staging_abc", "Staging") == "staging"
    with pytest.raises(ValueError):
        environment_of("ck_staging_abc", "production")
    with pytest.raises(ValueError):
        environment_of("ck_production_abc", "test")


def test_amounts_go_out_as_dollars_with_cents():
    assert [to_amount(c) for c in (847, 100, 5, 2500)] == ["8.47", "1.00", "0.05", "25.00"]


def test_what_an_approval_needs_next():
    def intent(*rails: dict[str, Any], **extra: Any) -> dict[str, Any]:
        return {"status": "active", "rails": list(rails), **extra}

    card = ["card"]
    active = {"rail": "agentic-token", "status": "active", "credentialFormats": card}
    pending = {"rail": "agentic-token", "status": "pending_verification", "credentialFormats": card}
    cvc = {
        "rail": "encrypted-card",
        "status": "pending_cvc_recollection",
        "credentialFormats": card,
    }
    config = {
        "verificationConfig": {"environment": "test", "publicApiKey": "pk", "allowanceId": "a"}
    }
    assert next_step(intent(active)) == "ready"
    assert next_step(intent(pending, **config)) == "verify"
    assert next_step(intent(pending)) == "failed"  # nothing to verify with
    assert next_step(intent(cvc)) == "cvc"
    assert next_step({**intent(active), "status": "expired"}) == "failed"
    assert (
        next_step(intent({"rail": "spt", "status": "active", "credentialFormats": ["identifier"]}))
        == "failed"
    )
