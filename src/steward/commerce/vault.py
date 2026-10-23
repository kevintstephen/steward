"""Credential vault: issues single-use payment tokens so the model never sees card details.

In the sandbox there are no real credentials; the vault's job is to be the only thing that
mints tokens, each bound to one merchant and amount, and only after the gateway has a mandate
decision or user approval to attach.
"""

from __future__ import annotations

from steward.commerce.payment import Authorization, PaymentToken


class Vault:
    def __init__(self) -> None:
        self.issued: list[PaymentToken] = []

    def issue(self, merchant: str, amount_cents: int, authorization: Authorization) -> PaymentToken:
        token = PaymentToken(
            id=f"tok-{len(self.issued) + 1}",
            merchant=merchant,
            max_amount_cents=amount_cents,
            authorization=authorization,
        )
        self.issued.append(token)
        return token
