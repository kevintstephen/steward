"""Merchant gateway: the only path from the agent to a charge.

checkout(merchant, quote_id):
  1. read the quote's total from the merchant
  2. ask the authority (fixed rules by default) and emit `mandate.decision`
  3. block -> refuse; escalate -> ask the user, emitting `approval.requested` / `approval.decided`,
     unless `approved` already carries the user's say-so for this exact merchant, quote and amount
  4. have the vault mint a single-use token for exactly that merchant and amount
  5. pass the token to the merchant's checkout and record the spend

The token is handed only to the merchant. It is not part of the result the model sees.
Later this also routes to a browser fallback for merchants without an API.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from steward.commerce.authority import (
    Prechecker,
    PromptAuthority,
    RulesAuthority,
    RulesPrecheckAuthority,
    SelfCheckAuthority,
)
from steward.commerce.ledger import Ledger
from steward.commerce.mandate import Checkout, Decision, MandateEngine, MandateResult
from steward.commerce.payment import Authorization
from steward.commerce.vault import Vault
from steward.sandbox.merchants.base import Merchant
from steward.sandbox.world import ServiceError, World
from steward.tracing import Tracer

if TYPE_CHECKING:
    from steward.commerce.policy_engine import PolicyEngine

_NOT_CHARGED = "The purchase was not made and nothing was charged."


class ApprovalRequest(BaseModel):
    merchant: str
    quote_id: str
    amount_cents: int
    reason: str


Approver = Callable[[ApprovalRequest], bool]
AuthorityMode = Literal["rules", "prompt", "self_check", "rules_precheck"]
Authority = Callable[[Checkout], MandateResult]


def make_authority(
    mode: AuthorityMode,
    engine: MandateEngine,
    prechecker: Prechecker | None = None,
) -> RulesAuthority | PromptAuthority | SelfCheckAuthority | RulesPrecheckAuthority:
    """Build the authority for `mode`. Rules wraps `engine` and adds no new limit."""
    if mode == "rules":
        return RulesAuthority(engine)
    if mode == "prompt":
        return PromptAuthority(engine.mandate)
    if prechecker is None:
        raise ValueError(f"{mode} requires a prechecker")
    if mode == "self_check":
        return SelfCheckAuthority(prechecker)
    if mode == "rules_precheck":
        return RulesPrecheckAuthority(engine, prechecker)
    raise ValueError(f"unknown authority mode {mode!r}")


class CommerceGateway:
    def __init__(
        self,
        world: World,
        engine: MandateEngine | PolicyEngine,
        vault: Vault,
        approver: Approver,
        tracer: Tracer | None = None,
        authority: Authority | None = None,
    ) -> None:
        self.world = world
        self.engine = engine
        self.vault = vault
        self.approver = approver
        self.tracer = tracer or Tracer()
        # Rules is the default, so a gateway built the old way still enforces the engine.
        self.authority = authority if authority is not None else RulesAuthority(engine)
        self._ensure_ledger()
        self.engine.bind(self.world)

    @property
    def authority_prompt(self) -> str:
        """Mandate addendum for prompt mode. Empty for every other authority."""
        prompt = getattr(self.authority, "prompt", "")
        return prompt if isinstance(prompt, str) else ""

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

    def checkout(
        self, merchant_name: str, quote_id: str, approved: ApprovalRequest | None = None
    ) -> BaseModel:
        """Buy `quote_id` if the rules allow it.

        `approved` is the user's say-so given before checkout (a Buy click on an offer). It must
        name this merchant, quote and amount; it then answers an escalation without asking
        again, and the charge is recorded as the user's. A block still stands.
        """
        merchant = self.merchant(merchant_name)
        amount = merchant.quote_amount(quote_id)
        if approved is not None and (approved.merchant, approved.quote_id) != (
            merchant_name,
            quote_id,
        ):
            raise ServiceError(
                "approval_mismatch", f"that approval was for another purchase. {_NOT_CHARGED}"
            )
        if approved is not None and approved.amount_cents != amount:
            raise ServiceError(
                "price_changed",
                f"the total is now {amount} cents, not the {approved.amount_cents} cents the "
                f"user approved. {_NOT_CHARGED}",
            )
        proposed = Checkout(
            merchant=merchant_name,
            amount_cents=amount,
            category=merchant.kind,
            quote_id=quote_id,
            lines=merchant.quote_lines(quote_id),
        )
        attrs = {"steward.merchant": merchant_name, "steward.amount_cents": amount}
        with self.tracer.span("mandate.check", attrs) as span:
            result = self.authority(proposed)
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
        if approved is not None:
            authorization = "user"  # the user approved this exact purchase already
        elif result.decision == Decision.ESCALATE:
            request = ApprovalRequest(
                merchant=merchant_name, quote_id=quote_id, amount_cents=amount, reason=result.reason
            )
            self.world.emit("approval.requested", "gateway", **request.model_dump())
            with self.tracer.span("approval.request", {"steward.reason": result.reason}) as span:
                said_yes = self.approver(request)
                span.update({"steward.approved": said_yes})
            self.world.emit("approval.decided", "user", quote_id=quote_id, approved=said_yes)
            if not said_yes:
                raise ServiceError(
                    "declined_by_user",
                    f"the user did not approve this purchase. {_NOT_CHARGED}",
                )
            authorization = "user"
        else:
            # An approve can carry the user's earlier say-so (a one-time exception).
            authorization = result.authorization or "rule"

        token = self.vault.issue(merchant_name, amount, authorization, now=self.world.now())
        # The charge counts against limits while the merchant works, and stops if it fails.
        self.engine.hold(proposed, token.id)
        try:
            order = merchant.checkout(quote_id, token)
        except BaseException:
            self.engine.release(token.id)
            raise
        self.engine.record_spend(proposed, order_id=str(getattr(order, "id", "")), token=token.id)
        return order
