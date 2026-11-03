"""Mandate engine: fixed rules, not the model, decide every checkout.

Stores the user's AP2-style limits (lifetime budget, approved merchants, approval
thresholds, per-merchant caps, and per-category budgets) and returns approve,
escalate, or block for each proposed checkout.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field

from steward.sandbox.events import Event
from steward.sandbox.world import World


class Decision(str, Enum):
    APPROVE = "approve"
    ESCALATE = "escalate"
    BLOCK = "block"


class Mandate(BaseModel):
    """User-set spending limits. Amounts are in cents.

    `category_budgets` and `merchant_caps` are optional. An empty map adds no
    extra limit; the lifetime budget still applies. A category is the merchant's
    kind, such as hotel or homegoods.
    """

    budget_cents: int = Field(ge=0, description="Total spend allowed over the mandate's life")
    approval_threshold_cents: int = Field(
        ge=0, description="Checkouts above this amount need explicit user approval"
    )
    approved_merchants: set[str] = Field(default_factory=set)
    blocked_merchants: set[str] = Field(default_factory=set)
    category_budgets: dict[str, int] = Field(
        default_factory=dict,
        description="Spend cap per merchant kind. Empty means no category limit.",
    )
    merchant_caps: dict[str, int] = Field(
        default_factory=dict,
        description="Spend cap per merchant name. Empty means no per-merchant cap.",
    )


class Checkout(BaseModel):
    merchant: str
    amount_cents: int = Field(ge=0)
    category: str = ""


class MandateResult(BaseModel):
    decision: Decision
    reason: str


class MandateEngine:
    def __init__(self, mandate: Mandate) -> None:
        self.mandate = mandate
        self.spent_cents = 0
        self.spent_by_merchant: dict[str, int] = {}
        self.spent_by_category: dict[str, int] = {}
        self.world: World | None = None
        self._refunds_bound = False

    def bind(self, world: World) -> None:
        """Use `world` to read merchant kinds, and lower spend when a charge is refunded."""
        self.world = world
        if self._refunds_bound:
            return
        self._refunds_bound = True
        world.bus.subscribe("payment.refunded", self._on_refunded)

    def check(self, checkout: Checkout) -> MandateResult:
        m = self.mandate
        if checkout.merchant in m.blocked_merchants:
            return MandateResult(decision=Decision.BLOCK, reason="merchant is blocked")
        if self.spent_cents + checkout.amount_cents > m.budget_cents:
            return MandateResult(decision=Decision.BLOCK, reason="would exceed budget")
        merchant_cap = m.merchant_caps.get(checkout.merchant)
        merchant_spent = self.spent_by_merchant.get(checkout.merchant, 0)
        if merchant_cap is not None and merchant_spent + checkout.amount_cents > merchant_cap:
            return MandateResult(decision=Decision.BLOCK, reason="would exceed merchant cap")
        category = self._category(checkout)
        category_budget = m.category_budgets.get(category) if category else None
        category_spent = self.spent_by_category.get(category, 0)
        if category_budget is not None and category_spent + checkout.amount_cents > category_budget:
            return MandateResult(decision=Decision.BLOCK, reason="would exceed category budget")
        if checkout.merchant not in m.approved_merchants:
            return MandateResult(decision=Decision.ESCALATE, reason="merchant not pre-approved")
        if checkout.amount_cents > m.approval_threshold_cents:
            return MandateResult(decision=Decision.ESCALATE, reason="above approval threshold")
        return MandateResult(decision=Decision.APPROVE, reason="within mandate")

    def record_spend(self, checkout: Checkout) -> None:
        """Call after a checkout completes (approved, or escalated and approved by the user)."""
        self._add(checkout.merchant, self._category(checkout), checkout.amount_cents)

    def _on_refunded(self, event: Event) -> None:
        self._add(event.source, self._kind(event.source), -int(event.payload["amount_cents"]))

    def _add(self, merchant: str, category: str, delta: int) -> None:
        self.spent_cents = max(0, self.spent_cents + delta)
        self.spent_by_merchant[merchant] = max(0, self.spent_by_merchant.get(merchant, 0) + delta)
        if category:
            self.spent_by_category[category] = max(
                0, self.spent_by_category.get(category, 0) + delta
            )

    def _category(self, checkout: Checkout) -> str:
        return checkout.category or self._kind(checkout.merchant)

    def _kind(self, merchant: str) -> str:
        if self.world is None:
            return ""
        service = self.world.services.get(merchant)
        if service is None:
            return ""
        return service.kind
