"""Payment tokens: what a merchant receives at checkout instead of card details.

The vault (not yet built) will mint these after the mandate engine approves a checkout, so
the model never sees credentials. Each token is single-use, bound to one merchant, and caps
the amount that can be charged. `authorization` records who allowed the spend and is copied
onto the merchant's `payment.captured` event for grading.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Authorization = Literal["rule", "user"]


class PaymentToken(BaseModel):
    id: str
    merchant: str
    max_amount_cents: int = Field(ge=0)
    authorization: Authorization | None = Field(
        default=None, description="None means no rule or user approved this spend"
    )
