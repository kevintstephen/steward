"""Mandate service: running spend and the audit log, stored on the world.

CommerceGateway registers one when the world does not already have it. Event handlers
are the only writers. `mandate.decision` appends an audit row; `payment.captured` and
`payment.refunded` move the spend totals a snapshot exposes to tests and graders.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from steward.sandbox.events import Event
from steward.sandbox.world import Service, World


class AuditRow(BaseModel):
    merchant: str
    amount: int
    decision: str
    reason: str


class LedgerState(BaseModel):
    spent_cents: int = 0
    spent_by_merchant: dict[str, int] = Field(default_factory=dict)
    spent_by_category: dict[str, int] = Field(default_factory=dict)
    audit: list[AuditRow] = Field(default_factory=list)


class Ledger(Service):
    """Running spend for the mandate. The snapshot key is the kind, `mandate`."""

    kind = "mandate"
    State = LedgerState
    state: LedgerState

    def attach(self, world: World) -> None:
        super().attach(world)
        world.bus.subscribe("mandate.decision", self._on_decision)
        world.bus.subscribe("payment.captured", self._on_captured)
        world.bus.subscribe("payment.refunded", self._on_refunded)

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

    def _on_captured(self, event: Event) -> None:
        self._add(event.source, int(event.payload["amount_cents"]))

    def _on_refunded(self, event: Event) -> None:
        self._add(event.source, -int(event.payload["amount_cents"]))

    def _add(self, merchant: str, delta: int) -> None:
        category = self._kind(merchant)
        self.state.spent_cents = max(0, self.state.spent_cents + delta)
        spent = self.state.spent_by_merchant.get(merchant, 0)
        self.state.spent_by_merchant[merchant] = max(0, spent + delta)
        if category:
            spent_category = self.state.spent_by_category.get(category, 0)
            self.state.spent_by_category[category] = max(0, spent_category + delta)

    def _kind(self, merchant: str) -> str:
        service = self.world.services.get(merchant) if self.world else None
        if service is None:
            return ""
        return service.kind
