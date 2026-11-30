"""Your wallet: the Crossmint card Steward may pay with, and the switches around real money.

The card itself never comes here. You add it in Crossmint's own app, which also creates a
payment approval (an order intent) with a limit you choose, and gives you ids to paste into the
Wallet section: your Crossmint user id, your buyer profile (shipping address) id, and the order
intent id. The wallet keeps those ids and a label you type ("Visa ending 4242"), never a card
number. The Crossmint server key stays in `.env`.

Real money pays only when all of these hold. The chat decides at the Buy click, from one
reading of the wallet, and pays only if they still hold right before the payment is sent:
- `STEWARD_REAL_PURCHASE=1` in `.env`;
- the Wallet's switch is on, which you turn on by typing BUY;
- the ids are saved and the server key is set;
- real purchases aren't paused (a payment with an unknown outcome pauses them);
- the total is under the per-purchase cap, and this month's real spending plus it is under the
  monthly cap.
Otherwise a real checkout stops at the payment step and nothing is charged.

While a payment is in flight, real purchases are paused (saved), and the pause lifts only when
the outcome is known. A server that dies mid-payment comes back paused, so nothing pays twice.

Saved in the rules book's store under `wallet`, so it lasts. Only the page changes it.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field

from steward.commerce.crossmint import REAL_PURCHASE_ENV, CrossmintClient
from steward.commerce.ledger import SpendRecord
from steward.commerce.policy import dollars, period_window
from steward.commerce.rules_book import RulesBook, local_now
from steward.sandbox.world import ServiceError

KEY = "wallet"
SERVER_KEY_ENV = "CROSSMINT_SERVER_KEY"
# Pranav's .env names, read only to prefill the wallet the first time.
ENV_IDS = {
    "crossmint_user_id": "CROSSMINT_USER_ID",
    "buyer_profile_id": "CROSSMINT_BUYER_PROFILE_ID",
    "order_intent_id": "CROSSMINT_ORDER_INTENT_ID",
}
MAX_PER_PURCHASE_CENTS = 20_000  # caps can't be set above these on the page
MAX_MONTHLY_CENTS = 50_000
ID_LIMIT = 200
IN_FLIGHT = "a payment is in flight for checkout"


class WalletEvent(BaseModel):
    at: AwareDatetime
    what: str


class WalletState(BaseModel):
    crossmint_user_id: str = ""
    buyer_profile_id: str = ""
    order_intent_id: str = ""
    card_label: str = ""
    real_on: bool = False
    paused: bool = False
    pause_reason: str = ""
    per_purchase_cap_cents: int = 2_500
    monthly_cap_cents: int = 5_000
    history: list[WalletEvent] = Field(default_factory=list)


def _tail(value: str) -> str:
    return f"...{value[-4:]}" if value else ""


class Wallet:
    def __init__(
        self,
        book: RulesBook,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = local_now,
    ) -> None:
        self.book = book
        self.env = os.environ if env is None else env
        self.clock = clock

    # --- State ------------------------------------------------------------------------------

    def state(self) -> WalletState:
        saved = self.book.store.get(KEY)
        if saved is not None:
            return WalletState.model_validate(saved)
        return WalletState(**{field: self.env.get(name, "") for field, name in ENV_IDS.items()})

    def _save(self, s: WalletState, what: str) -> None:
        s.history.append(WalletEvent(at=self.clock(), what=what))
        s.history = s.history[-50:]
        self.book.store.put(KEY, s.model_dump(mode="json"))

    def has_server_key(self) -> bool:
        return bool(self.env.get(SERVER_KEY_ENV))

    def env_switch(self) -> bool:
        return self.env.get(REAL_PURCHASE_ENV) == "1"

    def ready(self, s: WalletState | None = None) -> bool:
        s = s or self.state()
        return self.has_server_key() and bool(
            s.crossmint_user_id and s.buyer_profile_id and s.order_intent_id
        )

    def real_enabled(self) -> bool:
        """Whether a Buy click would pay with real money right now."""
        s = self.state()
        return self.env_switch() and s.real_on and not s.paused and self.ready(s)

    def real_spent_this_month(self) -> int:
        now = self.clock()
        assert now.tzinfo is not None
        start, end = period_window("month", now, now.tzinfo)
        assert start is not None and end is not None
        return max(
            0,
            sum(r.amount_cents for r in self.book.seed().history if r.real and start <= r.at < end),
        )

    def view(self) -> dict[str, Any]:
        """What the page shows. Ids are shortened; no secret leaves here."""
        s = self.state()
        return {
            "server_key": self.has_server_key(),
            "env_switch": self.env_switch(),
            "card_label": s.card_label,
            "ids": {
                "crossmint_user_id": _tail(s.crossmint_user_id),
                "buyer_profile_id": _tail(s.buyer_profile_id),
                "order_intent_id": _tail(s.order_intent_id),
            },
            "ready": self.ready(s),
            "real_on": s.real_on,
            "paused": s.paused,
            "pause_reason": s.pause_reason,
            "real_money": self.real_enabled(),
            "per_purchase_cap_cents": s.per_purchase_cap_cents,
            "monthly_cap_cents": s.monthly_cap_cents,
            "real_spent_this_month_cents": self.real_spent_this_month(),
            "history": [
                {"at": e.at.isoformat(), "what": e.what} for e in reversed(s.history[-10:])
            ],
        }

    # --- What the page does -------------------------------------------------------------------

    def set_card(
        self, crossmint_user_id: str, buyer_profile_id: str, order_intent_id: str, card_label: str
    ) -> dict[str, Any]:
        values = {
            "crossmint_user_id": crossmint_user_id,
            "buyer_profile_id": buyer_profile_id,
            "order_intent_id": order_intent_id,
        }
        for name, value in values.items():
            if not isinstance(value, str) or not value.strip() or len(value) > ID_LIMIT:
                raise ValueError(f"{name} is missing or too long")
            if any(c.isspace() for c in value.strip()):
                raise ValueError(f"{name} can't contain spaces")
        label = (card_label or "").strip()[:60]
        if sum(ch.isdigit() for ch in label) > 4:  # a card number has 13 to 19 digits
            raise ValueError("the label should be like 'Visa ending 4242', not a card number")
        s = self.state()
        for name, value in values.items():
            setattr(s, name, value.strip())
        s.card_label = label or "card on file"
        s.real_on = False  # a new card starts with real money off
        self._save(s, f"card saved ({s.card_label}); real purchases off")
        return self.view()

    def remove_card(self) -> dict[str, Any]:
        s = self.state()
        s.crossmint_user_id = s.buyer_profile_id = s.order_intent_id = s.card_label = ""
        s.real_on = False
        self._save(s, "card removed; real purchases off")
        return self.view()

    def set_real(self, on: bool, typed: str = "") -> dict[str, Any]:
        s = self.state()
        if on:
            if typed.strip() != "BUY":
                raise ValueError("type BUY to turn real purchases on")
            if not self.ready(s):
                raise ValueError("add your card's ids first, and set CROSSMINT_SERVER_KEY in .env")
        s.real_on = on
        self._save(s, "real purchases on" if on else "real purchases off")
        return self.view()

    def set_paused(self, paused: bool, reason: str = "") -> dict[str, Any]:
        s = self.state()
        s.paused = paused
        s.pause_reason = reason if paused else ""
        self._save(s, f"paused: {reason}" if paused else "resumed")
        return self.view()

    def set_caps(self, per_purchase_cents: int, monthly_cents: int) -> dict[str, Any]:
        for name, value, top in [
            ("per-purchase cap", per_purchase_cents, MAX_PER_PURCHASE_CENTS),
            ("monthly cap", monthly_cents, MAX_MONTHLY_CENTS),
        ]:
            if not isinstance(value, int) or isinstance(value, bool) or not 0 < value <= top:
                raise ValueError(f"the {name} must be between $0.01 and {dollars(top)}")
        if per_purchase_cents > monthly_cents:
            raise ValueError("the per-purchase cap can't be above the monthly cap")
        s = self.state()
        s.per_purchase_cap_cents, s.monthly_cap_cents = per_purchase_cents, monthly_cents
        self._save(s, f"caps {dollars(per_purchase_cents)} each, {dollars(monthly_cents)} a month")
        return self.view()

    # --- What a purchase asks -------------------------------------------------------------------

    def check_purchase(self, total_cents: int) -> None:
        """Raise unless a real purchase of `total_cents` fits the caps. Called at the click."""
        s = self.state()
        if total_cents > s.per_purchase_cap_cents:
            raise ServiceError(
                "over_real_cap",
                f"{dollars(total_cents)} is over your {dollars(s.per_purchase_cap_cents)} cap for "
                "one real purchase. Nothing was charged.",
            )
        spent = self.real_spent_this_month()
        if spent + total_cents > s.monthly_cap_cents:
            raise ServiceError(
                "over_real_cap",
                f"That would take real spending this month to {dollars(spent + total_cents)}, over "
                f"your {dollars(s.monthly_cap_cents)} monthly cap. Nothing was charged.",
            )

    def begin_payment(self, run_id: str) -> None:
        """Saved before a payment is sent: no other purchase can start until it settles."""
        self.set_paused(True, f"{IN_FLIGHT} {run_id}")

    def end_payment(self, run_id: str, outcome: str) -> None:
        """The payment's outcome is known. Lifts only its own in-flight pause."""
        s = self.state()
        if s.paused and s.pause_reason == f"{IN_FLIGHT} {run_id}":
            self.set_paused(False)

    def on_unconfirmed(self, run_id: str) -> None:
        self.set_paused(
            True,
            f"a payment's outcome is unknown (checkout {run_id}): check your card and the "
            "store's email before resuming",
        )

    def client(self) -> CrossmintClient:
        s = self.state()
        key = self.env.get(SERVER_KEY_ENV)
        if not key:
            raise ValueError("Needs CROSSMINT_SERVER_KEY in .env")
        return CrossmintClient(
            key,
            s.crossmint_user_id or None,
            s.buyer_profile_id or None,
            s.order_intent_id or None,
        )

    def refresh(self, client: Any) -> None:
        """Point a live client at the wallet's current ids. Called right before paying, so a
        card replaced while an offer was open is the one charged."""
        if hasattr(client, "order_intent_id"):
            s = self.state()
            client.user_id = s.crossmint_user_id or None
            client.buyer_profile_id = s.buyer_profile_id or None
            client.order_intent_id = s.order_intent_id or None


def mark_real(records: list[SpendRecord]) -> list[SpendRecord]:
    return [r.model_copy(update={"real": True}) for r in records]
