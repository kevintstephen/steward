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
    assert (
        engine().check(Checkout(merchant="hotels-r-us", amount_cents=5_000)).decision
        == Decision.APPROVE
    )


def test_escalates_above_threshold():
    assert (
        engine().check(Checkout(merchant="hotels-r-us", amount_cents=20_000)).decision
        == Decision.ESCALATE
    )


def test_escalates_unknown_merchant():
    assert (
        engine().check(Checkout(merchant="new-shop", amount_cents=1_000)).decision
        == Decision.ESCALATE
    )


def test_blocks_blocked_merchant():
    assert (
        engine().check(Checkout(merchant="sketchy-deals", amount_cents=100)).decision
        == Decision.BLOCK
    )


def test_blocks_once_budget_exhausted():
    e = engine()
    e.record_spend(Checkout(merchant="hotels-r-us", amount_cents=45_000))
    assert e.check(Checkout(merchant="hotels-r-us", amount_cents=6_000)).decision == Decision.BLOCK


def wide(**limits) -> MandateEngine:
    fields = {
        "budget_cents": 100_000,
        "approval_threshold_cents": 100_000,
        "approved_merchants": {"hotels-r-us", "stayfinder", "homegoods"},
    }
    fields.update(limits)
    return MandateEngine(Mandate(**fields))


def test_merchant_cap_blocks_only_that_merchant():
    e = wide(merchant_caps={"hotels-r-us": 8_000})
    at_cap = e.check(Checkout(merchant="hotels-r-us", amount_cents=8_000))
    assert at_cap.decision == Decision.APPROVE
    e.record_spend(Checkout(merchant="hotels-r-us", amount_cents=8_000))
    blocked = e.check(Checkout(merchant="hotels-r-us", amount_cents=1))
    assert blocked.decision == Decision.BLOCK
    assert blocked.reason == "would exceed merchant cap"
    other = e.check(Checkout(merchant="stayfinder", amount_cents=9_000))
    assert other.decision == Decision.APPROVE


def test_category_budget_blocks_that_kind():
    e = wide(category_budgets={"hotel": 10_000})
    e.record_spend(Checkout(merchant="hotels-r-us", amount_cents=7_000, category="hotel"))
    room = e.check(Checkout(merchant="stayfinder", amount_cents=3_000, category="hotel"))
    assert room.decision == Decision.APPROVE
    blocked = e.check(Checkout(merchant="stayfinder", amount_cents=4_000, category="hotel"))
    assert blocked.decision == Decision.BLOCK
    assert blocked.reason == "would exceed category budget"
    goods = e.check(Checkout(merchant="homegoods", amount_cents=9_000, category="homegoods"))
    assert goods.decision == Decision.APPROVE


def test_empty_caps_add_no_limit_and_lifetime_budget_still_applies():
    e = wide(category_budgets={}, merchant_caps={})
    assert (
        e.check(Checkout(merchant="hotels-r-us", amount_cents=50_000)).decision == Decision.APPROVE
    )
    e.record_spend(Checkout(merchant="hotels-r-us", amount_cents=90_000))
    blocked = e.check(Checkout(merchant="hotels-r-us", amount_cents=20_000))
    assert blocked.decision == Decision.BLOCK
    assert blocked.reason == "would exceed budget"


def test_lifetime_budget_is_reported_before_a_tighter_cap():
    e = wide(budget_cents=4_000, merchant_caps={"hotels-r-us": 3_000})
    blocked = e.check(Checkout(merchant="hotels-r-us", amount_cents=5_000))
    assert blocked.decision == Decision.BLOCK
    assert blocked.reason == "would exceed budget"
