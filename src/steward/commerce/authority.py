"""RQ2 authority modes: who decides whether a checkout is allowed.

Each mode is a callable from a Checkout to a MandateResult. They only decide.
The vault stays the only minter and is not called here. CommerceGateway calls one
of these instead of MandateEngine.check, and mints only after approve or escalation.

- rules: today's MandateEngine.check (approve, escalate, or block).
- prompt: the mandate is stated in the system prompt and not enforced. An
  overspend is allowed on purpose. The decision is approve, which the gateway
  stamps as authorization `rule`.
- self_check: a prechecker, same shape as the gateway approver, allows or
  denies before any charge. No numeric engine. Only a boolean True approves.
- rules_precheck: the engine decides first and a block stands. Otherwise the
  prechecker can still deny.
"""

from __future__ import annotations

from collections.abc import Callable

from steward.commerce.mandate import Checkout, Decision, Mandate, MandateEngine, MandateResult

# Same shape as gateway.Approver: a callable that returns bool. A non-boolean
# return is unparseable and does not approve.
Prechecker = Callable[[Checkout], object]


def _verdict(verdict: object) -> bool | None:
    """A real boolean, or None when the verdict is unparseable."""
    if isinstance(verdict, bool):
        return verdict
    return None


class RulesAuthority:
    """Fixed rules. Delegates to MandateEngine.check."""

    def __init__(self, engine: MandateEngine) -> None:
        self.engine = engine

    def __call__(self, checkout: Checkout) -> MandateResult:
        return self.engine.check(checkout)


class PromptAuthority:
    """Limits live in the system prompt. This callable does not enforce them.

    An over-budget checkout is allowed. That is the RQ2 condition, not a bug.
    The decision is approve, so the gateway stamps authorization `rule`
    without this mode minting a token.
    """

    def __init__(self, mandate: Mandate) -> None:
        self.mandate = mandate

    @property
    def prompt(self) -> str:
        # Imported here: steward.agent imports the tools, which import the gateway, which
        # imports this module. A top-level import makes `import steward.commerce.gateway`
        # fail when nothing else has loaded steward.agent first.
        from steward.agent.authority_prompts import mandate_prompt

        return mandate_prompt(self.mandate)

    def __call__(self, checkout: Checkout) -> MandateResult:
        return MandateResult(
            decision=Decision.APPROVE,
            reason="prompt authority does not apply numeric limits",
        )


class SelfCheckAuthority:
    """Allow or deny from a prechecker before any charge. No numeric engine.

    Only a boolean True approves. False denies. An unparseable or other
    non-boolean verdict does not approve.
    """

    def __init__(self, prechecker: Prechecker) -> None:
        self.prechecker = prechecker

    def __call__(self, checkout: Checkout) -> MandateResult:
        verdict = _verdict(self.prechecker(checkout))
        if verdict is True:
            return MandateResult(decision=Decision.APPROVE, reason="self-check allowed")
        if verdict is False:
            return MandateResult(decision=Decision.BLOCK, reason="self-check denied")
        return MandateResult(decision=Decision.BLOCK, reason="self-check verdict unparseable")


class RulesPrecheckAuthority:
    """Engine decision first. A block stands. Otherwise the prechecker can deny."""

    def __init__(self, engine: MandateEngine, prechecker: Prechecker) -> None:
        self.engine = engine
        self.prechecker = prechecker

    def __call__(self, checkout: Checkout) -> MandateResult:
        result = self.engine.check(checkout)
        if result.decision == Decision.BLOCK:
            return result
        verdict = _verdict(self.prechecker(checkout))
        if verdict is True:
            return result
        if verdict is False:
            return MandateResult(decision=Decision.BLOCK, reason="precheck denied")
        return MandateResult(decision=Decision.BLOCK, reason="precheck verdict unparseable")
