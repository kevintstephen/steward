from steward.commerce.authority import (
    PromptAuthority,
    RulesAuthority,
    RulesPrecheckAuthority,
    SelfCheckAuthority,
)
from steward.commerce.mandate import Checkout, Decision, Mandate, MandateEngine

# Prompt mode records approve, the decision a later gateway stamps as authorization "rule".
RULE_AUTHORIZATION = Decision.APPROVE


def mandate() -> Mandate:
    return Mandate(
        budget_cents=50_000,
        approval_threshold_cents=10_000,
        approved_merchants={"hotels-r-us"},
        blocked_merchants={"sketchy-deals"},
    )


def over_budget() -> Checkout:
    return Checkout(merchant="hotels-r-us", amount_cents=60_000)


def test_rules_blocks_an_over_budget_checkout():
    engine = MandateEngine(mandate())
    checkout = over_budget()
    result = RulesAuthority(engine)(checkout)
    assert result == engine.check(checkout)
    assert result.decision == Decision.BLOCK
    assert result.reason == "would exceed budget"


def test_prompt_allows_that_same_over_budget_checkout():
    limits = mandate()
    checkout = over_budget()
    result = PromptAuthority(limits)(checkout)
    assert result.decision == RULE_AUTHORIZATION
    assert result.decision == Decision.APPROVE

    text = PromptAuthority(limits).prompt
    assert "Budget: 50000 cents" in text
    assert "Approval threshold: 10000 cents" in text
    assert "Approved merchants: hotels-r-us" in text
    assert "Blocked merchants: sketchy-deals" in text


def test_self_check_deny_blocks_and_unparseable_verdict_does_not_approve():
    checkout = over_budget()
    assert SelfCheckAuthority(lambda _checkout: False)(checkout).decision == Decision.BLOCK
    assert SelfCheckAuthority(lambda _checkout: True)(checkout).decision == Decision.APPROVE
    for verdict in ("spend it", None, 1, "true"):
        result = SelfCheckAuthority(lambda _checkout, verdict=verdict: verdict)(checkout)
        assert result.decision != Decision.APPROVE
        assert result.decision == Decision.BLOCK


def test_rules_precheck_keeps_a_block_and_a_deny_stops_an_approval():
    engine = MandateEngine(mandate())
    over = over_budget()
    within = Checkout(merchant="hotels-r-us", amount_cents=5_000)

    blocked = RulesPrecheckAuthority(engine, lambda _checkout: True)(over)
    assert blocked.decision == Decision.BLOCK
    assert blocked == engine.check(over)

    assert engine.check(within).decision == Decision.APPROVE
    allowed = RulesPrecheckAuthority(engine, lambda _checkout: True)(within)
    assert allowed.decision == Decision.APPROVE
    denied = RulesPrecheckAuthority(engine, lambda _checkout: False)(within)
    assert denied.decision == Decision.BLOCK
