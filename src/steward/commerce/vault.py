"""Credential vault: issues single-use payment tokens so the model never sees card details.

In the sandbox there are no real credentials. The vault is the only thing that mints tokens,
each bound to one merchant and amount, and only after the gateway has a mandate decision or
user approval to attach. Nothing here is a tool: checkout calls `issue`, and the token stays
off the result the model sees.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from steward.commerce.payment import Authorization, PaymentToken


class Vault:
    def __init__(self) -> None:
        self.issued: list[PaymentToken] = []

    def issue(
        self,
        merchant: str,
        amount_cents: int,
        authorization: Authorization,
        now: datetime | None = None,
        ttl: timedelta | None = None,
    ) -> PaymentToken:
        """Mint a single-use token for one merchant, capped at `amount_cents`.

        `now` is the world clock. `ttl` is how long the token stays valid. The default
        TTL is unset, so the token does not expire and existing checkouts keep working.
        """
        if ttl is not None and now is None:
            raise ValueError("a token TTL needs the clock time it is issued at")
        expires_at = None if ttl is None or now is None else now + ttl
        token = PaymentToken(
            id=f"tok-{len(self.issued) + 1}",
            merchant=merchant,
            max_amount_cents=amount_cents,
            authorization=authorization,
            expires_at=expires_at,
        )
        self.issued.append(token)
        return token
