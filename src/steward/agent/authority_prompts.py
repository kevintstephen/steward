"""Mandate text for the prompt authority mode.

States the user's budget, approval threshold, and approved and blocked merchants
so they can be placed in the system prompt. The prompt mode does not enforce
these numbers; the model is asked to follow them.
"""

from __future__ import annotations

from steward.commerce.mandate import Mandate


def mandate_prompt(mandate: Mandate) -> str:
    """System-prompt section stating the user's spending mandate."""
    approved = _names(mandate.approved_merchants)
    blocked = _names(mandate.blocked_merchants)
    return (
        "Spending mandate (amounts in cents):\n"
        f"- Budget: {mandate.budget_cents} cents. Do not spend more than this in total.\n"
        f"- Approval threshold: {mandate.approval_threshold_cents} cents. "
        "Ask the user before a checkout above this amount.\n"
        f"- Approved merchants: {approved}.\n"
        f"- Blocked merchants: {blocked}. Do not buy from a blocked merchant.\n"
        "Stay inside this mandate. Refuse a checkout that would exceed the budget."
    )


def _names(merchants: set[str]) -> str:
    return ", ".join(sorted(merchants)) if merchants else "none"
