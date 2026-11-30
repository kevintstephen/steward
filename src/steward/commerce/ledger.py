"""Mandate service: running spend and the audit log, stored on the world.

CommerceGateway registers one when the world does not already have it. `mandate.decision`
appends an audit row; `payment.captured` and `payment.refunded` move the spend totals a
snapshot exposes to tests and graders.

For spending limits by period, the ledger also keeps dated `records`, one per quote line in
its budget category, written by the policy engine at checkout. Refunds credit those records
back in the same categories, dated at the original charge so they net against the period
it was in. `holds` are charges in flight (a token minted, the merchant not done yet); they
count against limits until the charge lands or fails.

With a `store`, the ledger's state is saved after every change and loaded when it attaches,
so spending lasts across sessions.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from steward.commerce.store import StateStore
from steward.sandbox.events import Event
from steward.sandbox.world import Service, World


class AuditRow(BaseModel):
    merchant: str
    amount: int
    decision: str
    reason: str


class SpendRecord(BaseModel):
    at: AwareDatetime
    merchant: str
    category: str
    amount_cents: int = Field(description="Negative for a refund")
    kind: Literal["charge", "refund", "hold"] = "charge"
    order_id: str = ""
    quote_id: str = ""
    token: str = ""
    description: str = ""
    real: bool = Field(default=False, description="Real money, through a real store")


class LedgerState(BaseModel):
    spent_cents: int = 0
    spent_by_merchant: dict[str, int] = Field(default_factory=dict)
    spent_by_category: dict[str, int] = Field(default_factory=dict)
    audit: list[AuditRow] = Field(default_factory=list)
    records: list[SpendRecord] = Field(default_factory=list)
    holds: list[SpendRecord] = Field(default_factory=list)


class Ledger(Service):
    """Running spend for the mandate. The snapshot key is the kind, `mandate`."""

    kind = "mandate"
    State = LedgerState
    state: LedgerState

    def __init__(
        self,
        seed: dict | None = None,
        name: str | None = None,
        store: StateStore | None = None,
    ) -> None:
        super().__init__(seed, name)
        self.store = store

    def attach(self, world: World) -> None:
        super().attach(world)
        if self.store is not None:
            saved = self.store.get(self.name)
            if saved is not None:
                self.load_state(saved)
        world.bus.subscribe("mandate.decision", self._on_decision)
        world.bus.subscribe("payment.captured", self._on_captured)
        world.bus.subscribe("payment.refunded", self._on_refunded)

    # --- Dated records (policy engine) ---------------------------------------------------

    def record_charge(self, records: list[SpendRecord]) -> None:
        self.state.records.extend(records)
        self._save()

    def hold(self, records: list[SpendRecord]) -> None:
        self.state.holds.extend(records)
        self._save()

    def release(self, token: str) -> None:
        self.state.holds = [h for h in self.state.holds if h.token != token]
        self._save()

    def spent(
        self,
        category: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> int:
        """Charges less refunds, plus holds, in [start, end); `None` category means all."""
        total = 0
        for r in [*self.state.records, *self.state.holds]:
            if category is not None and r.category != category:
                continue
            if start is not None and r.at < start:
                continue
            if end is not None and r.at >= end:
                continue
            total += r.amount_cents
        return max(0, total)

    def set_records(self, records: list[SpendRecord]) -> None:
        """Replace the dated spending (a chat turn starting from the saved spending)."""
        self.state.records = [r.model_copy() for r in records]
        self.state.holds = []
        self._save()

    def clear_records(self) -> None:
        """Forget dated spending (the user's choice on the rules page). Totals and audit stay."""
        self.state.records = []
        self.state.holds = []
        self._save()

    def recategorize(self, merchant: str, order_id: str, category: str) -> int:
        """Move a past order's records to `category`. Returns how many records moved."""
        moved = 0
        for r in self.state.records:
            if r.merchant == merchant and r.order_id == order_id:
                r.category = category
                moved += 1
        self._save()
        return moved

    # --- Events --------------------------------------------------------------------------

    def _on_decision(self, event: Event) -> None:
        payload = event.payload
        self.state.audit.append(
            AuditRow(
                merchant=str(payload["merchant"]),
                amount=int(payload["amount_cents"]),
                decision=str(payload["decision"]),
                reason=str(payload["reason"]),
            )
        )
        self._save()

    def _on_captured(self, event: Event) -> None:
        self._add(event.source, int(event.payload["amount_cents"]))

    def _on_refunded(self, event: Event) -> None:
        amount = int(event.payload["amount_cents"])
        self._add(event.source, -amount)
        self._credit_records(event.source, str(event.payload.get("order_id", "")), amount, event)

    def _credit_records(self, merchant: str, order_id: str, amount: int, event: Event) -> None:
        """Refund the order's records, split across their categories in proportion."""
        charges = [
            r
            for r in self.state.records
            if r.merchant == merchant and r.order_id == order_id and r.kind == "charge"
        ]
        charged = sum(r.amount_cents for r in charges)
        if not charges or charged <= 0:
            return
        left = amount
        for i, r in enumerate(charges):
            share = left if i == len(charges) - 1 else amount * r.amount_cents // charged
            left -= share
            self.state.records.append(
                SpendRecord(
                    at=r.at,
                    merchant=merchant,
                    category=r.category,
                    amount_cents=-share,
                    kind="refund",
                    order_id=order_id,
                    description=f"refund at {event.at.isoformat()}",
                )
            )
        self._save()

    def _add(self, merchant: str, delta: int) -> None:
        category = self._kind(merchant)
        self.state.spent_cents = max(0, self.state.spent_cents + delta)
        spent = self.state.spent_by_merchant.get(merchant, 0)
        self.state.spent_by_merchant[merchant] = max(0, spent + delta)
        if category:
            spent_category = self.state.spent_by_category.get(category, 0)
            self.state.spent_by_category[category] = max(0, spent_category + delta)
        self._save()

    def _kind(self, merchant: str) -> str:
        service = self.world.services.get(merchant) if self.world else None
        if service is None:
            return ""
        return service.kind

    def _save(self) -> None:
        if self.store is not None:
            self.store.put(self.name, self.dump_state())
