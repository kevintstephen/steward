"""Mandate engine: fixed rules, not the model, decide every checkout.

Stores the user's AP2-style limits (lifetime budget, approved merchants, approval
thresholds, per-merchant caps, and per-category budgets) and returns approve,
escalate, or block for each proposed checkout.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field

from steward.commerce.payment import Authorization
from steward.sandbox.events import Event
from steward.sandbox.merchants.base import QuoteLine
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
    quote_id: str = ""
    lines: list[QuoteLine] = Field(
        default_factory=list, description="What the quote buys; empty means one line, `category`"
    )


class MandateResult(BaseModel):
    decision: Decision
    reason: str
    authorization: Authorization | None = Field(
        default=None,
        description="Who allowed an approve: None means the rules; `user` means the user "
        "already approved this purchase (a one-time exception)",
    )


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

    def record_spend(self, checkout: Checkout, order_id: str = "", token: str = "") -> None:
        """Call after a checkout completes (approved, or escalated and approved by the user)."""
        self._add(checkout.merchant, self._category(checkout), checkout.amount_cents)

    # The gateway calls these on any engine. The v1 mandate has no holds or exceptions.
    def hold(self, checkout: Checkout, token: str) -> None:
        pass

    def release(self, token: str) -> None:
        pass

    def status(self, category: str | None = None) -> dict:
        """What the agent may see of its limits: budget, spent, what's left, who must approve."""
        m = self.mandate
        by_category = {
            name: {
                "budget_cents": cap,
                "spent_cents": self.spent_by_category.get(name, 0),
                "remaining_cents": max(0, cap - self.spent_by_category.get(name, 0)),
                "period": "total",
            }
            for name, cap in sorted(m.category_budgets.items())
            if category is None or name == category
        }
        return {
            "budget_cents": m.budget_cents,
            "spent_cents": self.spent_cents,
            "remaining_cents": max(0, m.budget_cents - self.spent_cents),
            "approval_threshold_cents": m.approval_threshold_cents,
            "approved_merchants": sorted(m.approved_merchants),
            "blocked_merchants": sorted(m.blocked_merchants),
            "categories": by_category,
            "note": "Purchases above the approval threshold, or from stores not on the approved "
            "list, need the user's approval. A purchase over a budget is blocked.",
        }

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
