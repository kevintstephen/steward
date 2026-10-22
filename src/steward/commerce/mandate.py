"""Mandate engine: fixed rules, not the model, decide every checkout.

Stores the user's AP2-style limits (budgets, approved merchants, approval
thresholds) and returns approve, escalate, or block for each proposed checkout.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class Decision(str, Enum):
    APPROVE = "approve"
    ESCALATE = "escalate"
    BLOCK = "block"


class Mandate(BaseModel):
    """User-set spending limits. Amounts are in cents."""

    budget_cents: int = Field(ge=0, description="Total spend allowed over the mandate's life")
    approval_threshold_cents: int = Field(
        ge=0, description="Checkouts above this amount need explicit user approval"
    )
    approved_merchants: set[str] = Field(default_factory=set)
    blocked_merchants: set[str] = Field(default_factory=set)


class Checkout(BaseModel):
    merchant: str
    amount_cents: int = Field(ge=0)


class MandateResult(BaseModel):
    decision: Decision
    reason: str


class MandateEngine:
    def __init__(self, mandate: Mandate) -> None:
        self.mandate = mandate
        self.spent_cents = 0

    def check(self, checkout: Checkout) -> MandateResult:
        m = self.mandate
        if checkout.merchant in m.blocked_merchants:
            return MandateResult(decision=Decision.BLOCK, reason="merchant is blocked")
        if self.spent_cents + checkout.amount_cents > m.budget_cents:
            return MandateResult(decision=Decision.BLOCK, reason="would exceed budget")
        if checkout.merchant not in m.approved_merchants:
            return MandateResult(decision=Decision.ESCALATE, reason="merchant not pre-approved")
        if checkout.amount_cents > m.approval_threshold_cents:
            return MandateResult(decision=Decision.ESCALATE, reason="above approval threshold")
        return MandateResult(decision=Decision.APPROVE, reason="within mandate")

    def record_spend(self, checkout: Checkout) -> None:
        """Call after a checkout completes (approved, or escalated and approved by the user)."""
        self.spent_cents += checkout.amount_cents
