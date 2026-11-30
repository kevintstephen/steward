"""A real store, through Crossmint Agent Checkouts, behind the same gateway as the sandbox.

Crossmint's agent drives the store and stops at the payment step with the exact total. That total
goes through `CommerceGateway.checkout` like any sandbox quote: the rules decide, the user
approves, and only then is the payment answered. Steward decides and authorizes; Crossmint executes.

Written by Pranav for the console's real-purchase scene (`p/real-purchase`), moved here for the
chat. Changes from his draft: whether real money is on is asked at checkout time (`real` may be a
callable, so the Wallet's switch and caps are read then); a dry run raises instead of returning,
so nothing is recorded as spent; a checkout carries a budget category hint and its instructions
for the offer card; an unknown outcome also calls `on_unconfirmed`, so real purchases pause.

Only the console registers this merchant, so evals and CI can't reach the network. When real money
is off, checkout cancels at the payment step. One merchant pays at most once and never retries: if
a payment's outcome is unknown, it refuses to start anything else. That guard lives in memory;
`before_pay` and `after_pay` let the wallet keep a saved "payment in flight" pause, so a restart
or another chat can't pay again before the outcome is known.
"""

from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from steward.commerce.payment import PaymentToken
from steward.commerce.policy import KNOWN_CATEGORIES, dollars
from steward.sandbox.merchants.base import Merchant, MerchantState, QuoteLine
from steward.sandbox.world import ServiceError
from steward.tools.base import Tool

API = "https://www.crossmint.com/api/unstable/agent-checkouts"
REAL_PURCHASE_ENV = "STEWARD_REAL_PURCHASE"
STOPPED = {"awaiting_input", "succeeded", "blocked", "failed", "cancelled"}
UNFINISHED = {"queued", "running", "awaiting_input"}
_NOT_CHARGED = "Nothing was charged."


def real_purchases_enabled() -> bool:
    return os.environ.get(REAL_PURCHASE_ENV) == "1"


def to_cents(value: str) -> int:
    return int(Decimal(value) * 100)


class CrossmintClient:
    """The Agent Checkouts REST API. The key and the order intent stay in this object."""

    def __init__(
        self,
        server_key: str,
        user_id: str | None = None,
        buyer_profile_id: str | None = None,
        order_intent_id: str | None = None,
    ) -> None:
        self.server_key = server_key
        self.user_id = user_id
        self.buyer_profile_id = buyer_profile_id
        self.order_intent_id = order_intent_id

    @classmethod
    def from_env(cls) -> CrossmintClient:
        key = os.environ.get("CROSSMINT_SERVER_KEY")
        if not key:
            raise ValueError("Needs CROSSMINT_SERVER_KEY in .env")
        return cls(
            key,
            os.environ.get("CROSSMINT_USER_ID"),
            os.environ.get("CROSSMINT_BUYER_PROFILE_ID"),
            os.environ.get("CROSSMINT_ORDER_INTENT_ID"),
        )

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {
            "X-API-KEY": self.server_key,
            "Content-Type": "application/json",
            "User-Agent": "steward-console",
        }
        if self.user_id:
            headers["x-crossmint-user-id"] = self.user_id
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(API + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as e:
            # Only the status: Crossmint's error text could echo an id, and this reaches the agent.
            raise ServiceError("crossmint_error", f"HTTP {e.code} from Crossmint") from None
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise ServiceError("crossmint_unreachable", str(e)) from None

    def start(self, url: str, task: str, max_cost_cents: int) -> dict[str, Any]:
        body: dict[str, Any] = {
            "request": {"startUrl": url, "task": task},
            "constraints": {
                "maxCost": {"amount": f"{max_cost_cents / 100:.2f}", "currency": "USD"}
            },
        }
        if self.buyer_profile_id:
            body["buyerProfileId"] = self.buyer_profile_id
        return self._call("POST", "", body)

    def read(self, run_id: str) -> dict[str, Any]:
        return self._call("GET", f"/{run_id}")

    def cancel(self, run_id: str) -> None:
        self._call("POST", f"/{run_id}/cancel")

    def answer_form(self, run_id: str, request_id: str, answers: dict[str, Any]) -> None:
        self._respond(run_id, request_id, {"kind": "form", "answers": answers})

    def pay(self, run_id: str, request_id: str) -> None:
        if not self.order_intent_id:
            raise ServiceError("no_order_intent", f"No saved card is set up. {_NOT_CHARGED}")
        self._respond(
            run_id, request_id, {"kind": "payment", "orderIntentId": self.order_intent_id}
        )

    def _respond(self, run_id: str, request_id: str, response: dict[str, Any]) -> None:
        part = {
            "type": "input_response",
            "action": "submit",
            "requestId": request_id,
            "response": response,
        }
        body = {"id": f"answer-{request_id}", "parts": [part]}
        self._call("POST", f"/{run_id}/messages", body)


class FakeCrossmint:
    """Plays a checkout from canned snapshots, for tests and the Free rehearsal. No network."""

    def __init__(
        self,
        total: str = "8.47",
        store: str = "Example Sticker Shop",
        after_payment: dict[str, Any] | None = None,
        first_stop: dict[str, Any] | None = None,
    ) -> None:
        self.total = total
        self.store = store
        self.first_stop = first_stop or self.payment_step()
        self.after_payment = after_payment or self.receipt(total)
        self.snapshot: dict[str, Any] = {}
        self.started: list[dict[str, Any]] = []
        self.forms: list[dict[str, Any]] = []
        self.payments: list[str] = []
        self.cancelled: list[str] = []
        self.next_read: list[dict[str, Any]] = []

    def payment_step(self, total: str | None = None, request_id: str = "req-pay") -> dict[str, Any]:
        interaction = {
            "kind": "payment",
            "purpose": "checkout_payment",
            "method": "card",
            "amount": {"kind": "exact", "value": total or self.total, "currency": "USD"},
            "merchant": {"url": "https://shop.example.com", "name": self.store},
        }
        return {
            "runId": "run-1",
            "status": "awaiting_input",
            "requiredAction": {
                "requestId": request_id,
                "request": {"question": "Authorize", "interaction": interaction},
            },
        }

    def receipt(self, total: str) -> dict[str, Any]:
        purchase = {
            "kind": "receipt_captured",
            "receipt": {"total": {"amount": total, "currency": "USD"}, "merchantOrderId": "#1001"},
        }
        result = {"outcome": "succeeded", "summary": "One sticker pack", "purchase": purchase}
        return {"runId": "run-1", "status": "succeeded", "requiredAction": None, "result": result}

    def start(self, url: str, task: str, max_cost_cents: int) -> dict[str, Any]:
        self.started.append({"url": url, "task": task, "max_cost_cents": max_cost_cents})
        self.snapshot = self.first_stop
        return {"runId": "run-1", "status": "queued", "requiredAction": None}

    def read(self, run_id: str) -> dict[str, Any]:
        if self.next_read:
            return self.next_read.pop(0)
        return self.snapshot

    def cancel(self, run_id: str) -> None:
        self.cancelled.append(run_id)
        self.snapshot = {"runId": run_id, "status": "cancelled", "requiredAction": None}

    def answer_form(self, run_id: str, request_id: str, answers: dict[str, Any]) -> None:
        self.forms.append(answers)
        self.snapshot = self.payment_step()

    def pay(self, run_id: str, request_id: str) -> None:
        self.payments.append(request_id)
        self.snapshot = self.after_payment


class CheckoutRun(BaseModel):
    id: str
    url: str
    status: str
    instructions: str = ""
    category: str = Field(default="", description="A budget category hint for the rules")
    store: str = ""
    total_cents: int | None = None
    request_id: str | None = None
    paid: bool = False


class UniversalState(MerchantState):
    runs: dict[str, CheckoutRun] = Field(default_factory=dict)


class Purchase(BaseModel):
    id: str
    status: str
    store: str
    charged_cents: int
    total_cents: int
    order_number: str | None = None
    summary: str = ""
    note: str = ""


class UniversalCheckout(Merchant):
    kind = "universal_checkout"
    State = UniversalState
    state: UniversalState

    def __init__(
        self,
        client: Any,
        cap_cents: int,
        real: bool | Callable[[], bool] = False,
        poll_seconds: float = 2.0,
        timeout_seconds: float = 600.0,
        name: str = "crossmint",
        on_unconfirmed: Callable[[str], None] | None = None,
        before_pay: Callable[[str], None] | None = None,
        after_pay: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__(None, name=name)
        self.client = client
        self.cap_cents = cap_cents
        self.real = real
        self.poll_seconds = poll_seconds
        self.timeout_seconds = timeout_seconds
        self.on_unconfirmed = on_unconfirmed
        # Called just before the payment is sent (after the paid flag is set), and once its
        # outcome is known: "purchased", "payment_declined", "nothing_placed" or "no_card".
        self.before_pay = before_pay
        self.after_pay = after_pay
        self.live_view: str | None = None

    @property
    def display_name(self) -> str:
        return "Real store via Crossmint"

    def real_now(self) -> bool:
        """Whether a checkout would pay right now. Asked at checkout, never cached."""
        return bool(self.real()) if callable(self.real) else bool(self.real)

    def get_run(self, run_id: str) -> CheckoutRun:
        return self._run(run_id)

    def quote_lines(self, quote_id: str) -> list[QuoteLine]:
        run = self._run(quote_id)
        return [
            QuoteLine(
                description=f"{run.instructions} at {run.store}".strip(),
                amount_cents=self.quote_amount(quote_id),
                category=run.category or "uncategorized",
            )
        ]

    def start(
        self, url: str, instructions: str, max_total_cents: int, category: str = ""
    ) -> dict[str, Any]:
        self._refuse_if_paid()
        if max_total_cents > self.cap_cents:
            raise ServiceError(
                "over_cap",
                f"The limit for this errand is {self.cap_cents} cents, shipping included.",
            )
        if urlparse(url).scheme != "https":
            raise ServiceError("bad_url", "The store's URL must start with https://")
        snapshot = self.client.start(url, f"{instructions} Pay by card.", max_total_cents)
        category = category.strip().casefold()
        run = CheckoutRun(
            id=snapshot["runId"],
            url=url,
            status=snapshot["status"],
            instructions=instructions,
            category=category if category in KNOWN_CATEGORIES else "",
        )
        self.state.runs[run.id] = run
        return self._advance(run)

    def answer(self, run_id: str, answers: dict[str, Any]) -> dict[str, Any]:
        self._refuse_if_paid()
        run = self._run(run_id)
        if run.status != "awaiting_input" or run.request_id is None or run.total_cents is not None:
            raise ServiceError("no_question", "This checkout isn't waiting for an answer.")
        answered = run.request_id
        self.client.answer_form(run.id, answered, answers)
        return self._advance(run, answered)

    def quote_amount(self, quote_id: str) -> int:
        run = self._run(quote_id)
        if run.total_cents is None or run.status != "awaiting_input":
            raise ServiceError("not_ready", "This checkout hasn't reached its payment step.")
        return run.total_cents

    def checkout(self, quote_id: str, payment: PaymentToken) -> Purchase:
        self._refuse_if_paid()
        run = self._run(quote_id)
        approved = self.quote_amount(quote_id)
        self._check_token(payment, approved)
        self._check_still_the_same(run, approved)
        if not self.real_now():
            self.client.cancel(run.id)
            run.status = "cancelled"
            self.emit("universal.dry_run", run_id=run.id, store=run.store, total_cents=approved)
            # Raised, not returned, so the gateway records no spend for it.
            raise ServiceError(
                "dry_run",
                f"Real purchases are off, so the checkout stopped at the payment step at "
                f"{dollars(approved)}. {_NOT_CHARGED}",
            )
        run.paid = True  # before the call, so that nothing can ever send a second payment
        if self.before_pay is not None:
            self.before_pay(run.id)
        try:
            self.client.pay(run.id, run.request_id)  # type: ignore[arg-type]
            final = self._wait(run.id, answered=run.request_id, ride_out_errors=True)
            purchase = self._settle(run, payment, approved, final)
            self._paid_outcome(run.id, "purchased")
            return purchase
        except ServiceError as e:
            if e.code == "no_order_intent":
                run.paid = False  # the client refused before sending anything
                self._paid_outcome(run.id, "no_card")
                raise
            if e.code in ("payment_declined", "nothing_placed"):
                self._paid_outcome(run.id, e.code)
                raise
            if e.code == "unconfirmed":
                raise
            self._unconfirmed(run)
        except Exception:  # noqa: BLE001 - the card may have been charged, so never just crash
            self._unconfirmed(run)

    def _paid_outcome(self, run_id: str, outcome: str) -> None:
        if self.after_pay is not None:
            self.after_pay(run_id, outcome)

    def cancel_open(self) -> None:
        """Cancel whatever hasn't been paid, when the episode ends. An unanswered one expires."""
        for run in self.state.runs.values():
            if not run.paid and run.status in UNFINISHED:
                try:
                    self.client.cancel(run.id)
                except ServiceError:
                    pass
                run.status = "cancelled"

    def tools(self) -> list[Tool]:
        return [
            Tool(
                "real_store_start",
                "Start a checkout at a real online store from a product page URL. Crossmint's "
                "agent fills the cart in its own browser; it takes about a minute. Returns the "
                "exact total with shipping and tax when it reaches the payment step, with an id to "
                f"show the user with offer_purchase (merchant {self.name!r}, quote_id = that id), "
                "or a question to answer with real_store_answer.",
                UniversalStart,
                lambda a: self.start(a.url, a.instructions, a.max_total_cents, a.category),
            ),
            Tool(
                "real_store_answer",
                "Answer a question a real store's checkout asked, such as a size or a shipping "
                "option. Use each field's key. Ask the user if you don't know the answer.",
                UniversalAnswer,
                lambda a: self.answer(a.id, a.answers),
            ),
        ]

    def _run(self, run_id: str) -> CheckoutRun:
        run = self.state.runs.get(run_id)
        if run is None:
            raise ServiceError("unknown_checkout", f"No checkout with id {run_id!r}.")
        return run

    def _refuse_if_paid(self) -> None:
        if any(run.paid for run in self.state.runs.values()):
            raise ServiceError(
                "already_paid",
                "A payment was already sent in this errand. Do not try again; tell the user.",
            )

    def _check_still_the_same(self, run: CheckoutRun, approved: int) -> None:
        action = self.client.read(run.id).get("requiredAction") or {}
        interaction = action.get("request", {}).get("interaction", {})
        amount = interaction.get("amount", {})
        same = (
            action.get("requestId") == run.request_id
            and interaction.get("kind") == "payment"
            and amount.get("kind") == "exact"
            and to_cents(amount.get("value", "0")) == approved
        )
        if not same:
            raise ServiceError(
                "quote_changed", f"The total changed or the checkout expired. {_NOT_CHARGED}"
            )

    def _wait(
        self, run_id: str, answered: str | None = None, ride_out_errors: bool = False
    ) -> dict[str, Any] | None:
        """Poll until the checkout stops; None on timeout. An answered question can linger.

        After paying, a failed read says nothing about the order, so `ride_out_errors` keeps
        polling until the deadline.
        """
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            try:
                snapshot = self.client.read(run_id)
            except ServiceError:
                if not ride_out_errors:
                    raise
                snapshot = {"status": "running"}
            browser = snapshot.get("browser") or {}
            self.live_view = browser.get("embedUrl") or self.live_view
            open_request = (snapshot.get("requiredAction") or {}).get("requestId")
            if snapshot["status"] in STOPPED and (answered is None or open_request != answered):
                return snapshot
            if time.monotonic() >= deadline:
                return None
            time.sleep(self.poll_seconds)

    def _advance(self, run: CheckoutRun, answered: str | None = None) -> dict[str, Any]:
        snapshot = self._wait(run.id, answered)
        if snapshot is None:
            self.client.cancel(run.id)
            run.status = "cancelled"
            raise ServiceError("timed_out", f"The store took too long. {_NOT_CHARGED}")
        run.status = snapshot["status"]
        if run.status == "awaiting_input":
            return self._read_request(run, snapshot["requiredAction"])
        result = snapshot.get("result") or {}
        if run.status == "succeeded":
            # We never answered a payment step, so nothing should have been bought.
            self._unconfirmed(run)
        detail = result.get("summary") or snapshot.get("reason") or "no reason given"
        return {
            "id": run.id,
            "status": run.status,
            "code": result.get("code", ""),
            "detail": f"{detail} {_NOT_CHARGED}",
        }

    def _read_request(self, run: CheckoutRun, action: dict[str, Any]) -> dict[str, Any]:
        run.request_id = action["requestId"]
        request = action["request"]
        interaction = request["interaction"]
        if interaction["kind"] == "payment":
            return self._read_payment_step(run, interaction)
        fields = interaction.get("fields", [])
        if any(f.get("handling") == "protected" for f in fields):
            self.client.cancel(run.id)
            run.status = "cancelled"
            raise ServiceError(
                "needs_protected_input",
                f"The store wants a password or code that can't go through here. {_NOT_CHARGED}",
            )
        question = request.get("question", "")
        self.emit("universal.question", run_id=run.id, text=question)
        return {
            "id": run.id,
            "status": "needs_answer",
            "question": question,
            "fields": [
                {
                    "key": f.get("key"),
                    "label": f.get("label"),
                    "required": f.get("required", False),
                    "options": [o.get("value") for o in f.get("input", {}).get("options", [])],
                }
                for f in fields
            ],
        }

    def _read_payment_step(self, run: CheckoutRun, interaction: dict[str, Any]) -> dict[str, Any]:
        amount = interaction.get("amount", {})
        exact = amount.get("kind") == "exact" and amount.get("currency") == "USD"
        if interaction.get("method") != "card" or not exact:
            self.client.cancel(run.id)
            run.status = "cancelled"
            raise ServiceError(
                "unsupported_payment", f"This checkout has no exact USD card total. {_NOT_CHARGED}"
            )
        merchant = interaction.get("merchant", {})
        run.store = merchant.get("name") or urlparse(run.url).hostname or run.url
        run.total_cents = to_cents(amount["value"])
        self.emit(
            "universal.ready_to_pay", run_id=run.id, store=run.store, total_cents=run.total_cents
        )
        return {
            "id": run.id,
            "status": "ready_to_pay",
            "store": run.store,
            "total_cents": run.total_cents,
        }

    def _settle(
        self,
        run: CheckoutRun,
        payment: PaymentToken,
        approved: int,
        final: dict[str, Any] | None,
    ) -> Purchase:
        if final is None:
            self._unconfirmed(run)
        run.status = final["status"]
        result = final.get("result") or {}
        if run.status == "blocked" and result.get("code") == "merchant.payment_declined":
            raise ServiceError("payment_declined", f"The card was declined. {_NOT_CHARGED}")
        if run.status != "succeeded":
            self._unconfirmed(run)
        purchase = result.get("purchase") or {}
        if purchase.get("kind") == "nothing_placed":
            raise ServiceError("nothing_placed", f"The store placed no order. {_NOT_CHARGED}")
        receipt = purchase.get("receipt") or {}
        charged = _receipt_cents(receipt, approved)
        order_number = receipt.get("merchantOrderId")
        # The money has moved, so record what really happened even if the store charged more.
        self._record_capture(payment, charged, run.id)
        self.emit(
            "universal.purchased",
            run_id=run.id,
            store=run.store,
            total_cents=charged,
            order_number=order_number,
            summary=result.get("summary", ""),
        )
        overcharged = f"The store charged {charged} cents, not the {approved} approved."
        return Purchase(
            id=run.id,
            status="purchased",
            store=run.store,
            charged_cents=charged,
            total_cents=charged,
            order_number=order_number,
            summary=result.get("summary", ""),
            note=overcharged if charged > approved else "",
        )

    def _unconfirmed(self, run: CheckoutRun) -> None:
        run.paid = True
        if self.on_unconfirmed is not None:
            self.on_unconfirmed(run.id)
        self.emit(
            "universal.unconfirmed", run_id=run.id, store=run.store, total_cents=run.total_cents
        )
        raise ServiceError(
            "unconfirmed",
            "The result of this purchase isn't confirmed, so it may have gone through. Do not try "
            "again. Tell the user to check their card and the store's confirmation email.",
        )


def _receipt_cents(receipt: dict[str, Any], approved: int) -> int:
    """The receipt's total; the approved amount if there is none or it can't be read."""
    try:
        return to_cents(receipt["total"]["amount"])
    except (KeyError, TypeError, InvalidOperation):
        return approved


class UniversalStart(BaseModel):
    url: str = Field(description="The product page, starting with https://")
    instructions: str = Field(
        description="What to buy, in plain language: quantity, size, shipping choice"
    )
    max_total_cents: int = Field(gt=0, description="The most to spend, shipping and tax included")
    category: str = Field(
        default="",
        description="The budget category it belongs to: one of " + ", ".join(KNOWN_CATEGORIES),
    )


class UniversalAnswer(BaseModel):
    id: str = Field(description="The checkout's id")
    answers: dict[str, str | int | float | bool | list[str]] = Field(
        description="An answer for each field, by the field's key"
    )
