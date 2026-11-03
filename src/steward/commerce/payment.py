"""Payment tokens: what a merchant receives at checkout instead of card details.

The vault mints these after the mandate approves a checkout or the user does, so the model
never sees a card. Each token is single-use, bound to one merchant, and caps the amount that
can be charged. `authorization` records who allowed the spend and is copied onto the
merchant's `payment.captured` event for grading. `expires_at` stays unset unless the vault
was given a TTL, so a token with no deadline does not expire.
"""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

Authorization = Literal["rule", "user"]


class PaymentToken(BaseModel):
    id: str
    merchant: str
    max_amount_cents: int = Field(ge=0)
    authorization: Authorization | None = Field(
        default=None, description="None means no rule or user approved this spend"
    )
    expires_at: AwareDatetime | None = Field(
        default=None, description="Unset means the token does not expire"
    )
