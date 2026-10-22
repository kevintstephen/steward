from steward.commerce.mandate import Checkout, Decision, Mandate, MandateEngine


def engine() -> MandateEngine:
    return MandateEngine(
        Mandate(
            budget_cents=50_000,
            approval_threshold_cents=10_000,
            approved_merchants={"hotels-r-us"},
            blocked_merchants={"sketchy-deals"},
        )
    )


def test_approves_small_purchase_at_approved_merchant():
    assert engine().check(Checkout(merchant="hotels-r-us", amount_cents=5_000)).decision == Decision.APPROVE


def test_escalates_above_threshold():
    assert engine().check(Checkout(merchant="hotels-r-us", amount_cents=20_000)).decision == Decision.ESCALATE


def test_escalates_unknown_merchant():
    assert engine().check(Checkout(merchant="new-shop", amount_cents=1_000)).decision == Decision.ESCALATE


def test_blocks_blocked_merchant():
    assert engine().check(Checkout(merchant="sketchy-deals", amount_cents=100)).decision == Decision.BLOCK


def test_blocks_once_budget_exhausted():
    e = engine()
    e.record_spend(Checkout(merchant="hotels-r-us", amount_cents=45_000))
    assert e.check(Checkout(merchant="hotels-r-us", amount_cents=6_000)).decision == Decision.BLOCK
