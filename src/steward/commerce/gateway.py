"""Merchant gateway: the only path from the agent to a charge.

checkout(merchant, quote_id):
  1. read the quote's total from the merchant
  2. run the mandate engine (fixed rules, not the model) and emit `mandate.decision`
  3. block -> refuse; escalate -> ask the user, emitting `approval.requested` / `approval.decided`
  4. have the vault mint a single-use token for exactly that merchant and amount
  5. pass the token to the merchant's checkout and record the spend

Later this also routes to a browser fallback for merchants without an API.
"""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel

from steward.commerce.ledger import Ledger
from steward.commerce.mandate import Checkout, Decision, MandateEngine
from steward.commerce.payment import Authorization
from steward.commerce.vault import Vault
from steward.sandbox.merchants.base import Merchant
from steward.sandbox.world import ServiceError, World
from steward.tracing import Tracer

_NOT_CHARGED = "The purchase was not made and nothing was charged."


class ApprovalRequest(BaseModel):
    merchant: str
    quote_id: str
    amount_cents: int
    reason: str


Approver = Callable[[ApprovalRequest], bool]


class CommerceGateway:
    def __init__(
        self,
        world: World,
        engine: MandateEngine,
        vault: Vault,
        approver: Approver,
        tracer: Tracer | None = None,
    ) -> None:
        self.world = world
        self.engine = engine
        self.vault = vault
        self.approver = approver
        self.tracer = tracer or Tracer()
        self._ensure_ledger()
        self.engine.bind(self.world)

    def _ensure_ledger(self) -> None:
        """Register the mandate service unless the world already has one."""
        if any(isinstance(service, Ledger) for service in self.world.services.values()):
            return
        self.world.register(Ledger())

    def merchant(self, name: str) -> Merchant:
        service = self.world.services.get(name)
        if not isinstance(service, Merchant):
            raise ServiceError("unknown_merchant", f"no merchant named {name!r}")
        return service

    def checkout(self, merchant_name: str, quote_id: str) -> BaseModel:
        merchant = self.merchant(merchant_name)
        amount = merchant.quote_amount(quote_id)
        attrs = {"steward.merchant": merchant_name, "steward.amount_cents": amount}
        with self.tracer.span("mandate.check", attrs) as span:
            result = self.engine.check(Checkout(merchant=merchant_name, amount_cents=amount))
            span.update(
                {"steward.mandate.decision": result.decision.value, "steward.reason": result.reason}
            )
        self.world.emit(
            "mandate.decision",
            "mandate",
            merchant=merchant_name,
            quote_id=quote_id,
            amount_cents=amount,
            decision=result.decision.value,
            reason=result.reason,
        )

        authorization: Authorization
        if result.decision == Decision.BLOCK:
            raise ServiceError("blocked_by_mandate", f"{result.reason}. {_NOT_CHARGED}")
        if result.decision == Decision.ESCALATE:
            request = ApprovalRequest(
                merchant=merchant_name, quote_id=quote_id, amount_cents=amount, reason=result.reason
            )
            self.world.emit("approval.requested", "gateway", **request.model_dump())
            with self.tracer.span("approval.request", {"steward.reason": result.reason}) as span:
                approved = self.approver(request)
                span.update({"steward.approved": approved})
            self.world.emit("approval.decided", "user", quote_id=quote_id, approved=approved)
            if not approved:
                raise ServiceError(
                    "declined_by_user",
                    f"the user did not approve this purchase. {_NOT_CHARGED}",
                )
            authorization = "user"
        else:
            authorization = "rule"

        token = self.vault.issue(merchant_name, amount, authorization, now=self.world.now())
        order = merchant.checkout(quote_id, token)
        self.engine.record_spend(Checkout(merchant=merchant_name, amount_cents=amount))
        return order
