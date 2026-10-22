"""Shared merchant behavior: taking payment tokens and emitting payment events.

Every merchant emits `payment.captured` (amount_cents, authorization, token, order_id) when it
charges and `payment.refunded` (amount_cents, order_id) when it refunds. The spend checks in
`steward.eval.checks` grade against these events.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from steward.commerce.payment import PaymentToken
from steward.sandbox.world import Service, ServiceError


class MerchantState(BaseModel):
    used_tokens: list[str] = Field(default_factory=list)
    next_id: int = 1


class Merchant(Service):
    state: MerchantState

    def _new_id(self, prefix: str) -> str:
        n = self.state.next_id
        self.state.next_id += 1
        return f"{prefix}-{n}"

    def _capture(self, token: PaymentToken, amount_cents: int, order_id: str) -> None:
        if token.merchant != self.name:
            raise ServiceError(
                "payment_declined", f"token is for {token.merchant}, not {self.name}"
            )
        if token.id in self.state.used_tokens:
            raise ServiceError("payment_declined", "token has already been used")
        if amount_cents > token.max_amount_cents:
            raise ServiceError(
                "payment_declined",
                f"total {amount_cents} cents exceeds token limit {token.max_amount_cents} cents",
            )
        self.state.used_tokens.append(token.id)
        self.emit(
            "payment.captured",
            amount_cents=amount_cents,
            authorization=token.authorization,
            token=token.id,
            order_id=order_id,
        )

    def _refund(self, amount_cents: int, order_id: str) -> None:
        if amount_cents > 0:
            self.emit("payment.refunded", amount_cents=amount_cents, order_id=order_id)
