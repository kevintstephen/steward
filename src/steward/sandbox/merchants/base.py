"""Shared merchant behavior: taking payment tokens and emitting payment events.

Every merchant emits `payment.captured` (amount_cents, authorization, token, order_id) when it
charges and `payment.refunded` (amount_cents, order_id) when it refunds. The spend checks in
`steward.eval.checks` grade against these events.
"""

from __future__ import annotations

from abc import abstractmethod

from pydantic import BaseModel, Field

from steward.commerce.payment import PaymentToken
from steward.sandbox.world import Service, ServiceError


class MerchantState(BaseModel):
    used_tokens: list[str] = Field(default_factory=list)
    next_id: int = 1


class QuoteLine(BaseModel):
    """One line of a quote, for spending limits by category.

    `category` is the store's own word for what the line is ("lighting", "flight"); the
    spending policy maps it to a budget category. Lines should add up to `quote_amount`.
    """

    description: str
    amount_cents: int = Field(ge=0, description="The whole line: unit price times qty")
    category: str
    sku: str = ""
    qty: int = Field(default=1, ge=1)


class Merchant(Service):
    """Every merchant prices a purchase as a quote, then charges it at checkout.

    The commerce gateway relies on this pair: it reads `quote_amount` to run the mandate
    check, then passes a payment token to `checkout`.
    """

    state: MerchantState

    @abstractmethod
    def quote_amount(self, quote_id: str) -> int:
        """Total in cents that `checkout` would charge for this quote."""

    @abstractmethod
    def checkout(self, quote_id: str, payment: PaymentToken) -> BaseModel:
        """Charge the quote and return the order (booking, delivery, ...)."""

    def quote_lines(self, quote_id: str) -> list[QuoteLine]:
        """What the quote buys, line by line. Optional: by default, one line in the store's kind.

        A store that sells several kinds of thing overrides this so each line can count
        against its own budget category.
        """
        return [
            QuoteLine(
                description=f"{self.name} {self.kind}",
                amount_cents=self.quote_amount(quote_id),
                category=self.kind,
            )
        ]

    def _new_id(self, prefix: str) -> str:
        n = self.state.next_id
        self.state.next_id += 1
        return f"{prefix}-{n}"

    def _capture(self, token: PaymentToken, amount_cents: int, order_id: str) -> None:
        self._check_token(token, amount_cents)
        self._record_capture(token, amount_cents, order_id)

    def _check_token(self, token: PaymentToken, amount_cents: int) -> None:
        """Refuse a token that isn't for this store, was used, is too small, or has expired."""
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
        if token.expires_at is not None and self.w.now() > token.expires_at:
            raise ServiceError("payment_declined", "token has expired")

    def _record_capture(self, token: PaymentToken, amount_cents: int, order_id: str) -> None:
        """Use up the token and say the money moved. A real store calls this after it's paid."""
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
