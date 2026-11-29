"""The policy engine behind the gateway: per-item categories, periods, holds and exceptions."""

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import BaseModel, Field

from steward.commerce.gateway import CommerceGateway
from steward.commerce.ledger import Ledger
from steward.commerce.mandate import Checkout
from steward.commerce.policy_engine import PolicyEngine
from steward.commerce.policy_service import PolicyService
from steward.commerce.vault import Vault
from steward.sandbox import ServiceError, World
from steward.sandbox.merchants import HomeGoods
from steward.sandbox.merchants.base import Merchant, MerchantState, QuoteLine

PT = timezone(timedelta(hours=-8))
T0 = datetime(2026, 11, 20, 10, tzinfo=PT)
HOME = {"line1": "450 Serra Mall", "city": "Stanford", "state": "CA", "zip": "94305"}
PRODUCTS = [
    {"sku": "lamp-desk", "name": "Brass Desk Lamp", "category": "lighting", "price_cents": 4_500},
    {"sku": "lamp-floor", "name": "Arc Floor Lamp", "category": "lighting", "price_cents": 12_900},
    {
        "sku": "phones",
        "name": "Studio Headphones",
        "category": "electronics",
        "price_cents": 19_900,
    },
    {"sku": "rake", "name": "Leaf Rake", "category": "garden", "price_cents": 2_500},
]


class VarietyOrder(BaseModel):
    id: str


class VarietyState(MerchantState):
    quotes: dict[str, list[QuoteLine]] = Field(default_factory=dict)
    totals: dict[str, int] = Field(default_factory=dict)
    fail: bool = False


class Variety(Merchant):
    """A test store whose quotes have several lines, with an optional fee off the lines."""

    kind = "variety"
    State = VarietyState
    state: VarietyState

    def add(self, quote_id: str, lines: list[tuple[str, int, str]], fee: int = 0) -> str:
        self.state.quotes[quote_id] = [
            QuoteLine(description=d, amount_cents=a, category=c) for d, a, c in lines
        ]
        self.state.totals[quote_id] = sum(a for _, a, _ in lines) + fee
        return quote_id

    def quote_amount(self, quote_id: str) -> int:
        return self.state.totals[quote_id]

    def quote_lines(self, quote_id: str) -> list[QuoteLine]:
        return list(self.state.quotes[quote_id])

    def checkout(self, quote_id, payment):
        if self.state.fail:
            raise ServiceError("out_of_stock", "gone")
        order_id = self._new_id("v")
        self._capture(payment, self.quote_amount(quote_id), order_id)
        return VarietyOrder(id=order_id)

    def refund(self, order_id: str, amount: int) -> None:
        self._refund(amount, order_id)


def setup(rules: dict, history=(), approve=True, start=T0):
    w = World(start)
    store = HomeGoods({"products": PRODUCTS}, name="homegoods")
    variety = Variety(name="variety")
    w.register(store)
    w.register(variety)
    w.register(Ledger({"records": list(history)}))
    service = PolicyService({"policy": rules})
    w.register(service)
    engine = PolicyEngine(service)
    asked = []
    gw = CommerceGateway(w, engine, Vault(), lambda r: asked.append(r) or approve)
    return w, gw, store, variety, service, engine, asked


def buy(gw, store, sku, qty=1):
    q = store.quote(sku, qty, HOME)
    return gw.checkout("homegoods", q.id)


def events(w, topic):
    return [e.payload for e in w.bus.log if e.topic == topic]


def past(at, category, cents, merchant="homegoods", order_id=""):
    return {
        "at": at.isoformat(),
        "merchant": merchant,
        "category": category,
        "amount_cents": cents,
        "order_id": order_id,
    }


HOUSEHOLD_100 = {"categories": {"household": {"budget_cents": 10_000}}}


# --- Categories per item ---------------------------------------------------------------------


def test_an_item_counts_against_its_own_category_not_the_store():
    w, gw, store, *_, engine, asked = setup(HOUSEHOLD_100)
    buy(gw, store, "lamp-desk")
    ledger = w.services["mandate"]
    assert [(r.category, r.amount_cents) for r in ledger.state.records] == [("household", 4_500)]
    household = engine.status("household")["categories"][0]
    assert (household["spent_cents"], household["remaining_cents"]) == (4_500, 5_500)
    assert asked == []


def test_an_item_the_policy_cannot_place_goes_to_the_user():
    _, gw, store, *_, asked = setup(HOUSEHOLD_100)
    buy(gw, store, "rake")
    assert "couldn't place 1 x Leaf Rake (garden)" in asked[0].reason


def test_a_mixed_cart_splits_across_categories_and_any_over_budget_line_blocks():
    rules = {"categories": {"electronics": {"budget_cents": 10_000}}}
    w, gw, _, variety, *_ = setup(rules)
    q = variety.add("q1", [("towels", 3_000, "bath"), ("speaker", 15_000, "electronics")])
    with pytest.raises(ServiceError, match="electronics budget: \\$0.00 of \\$100.00"):
        gw.checkout("variety", q)
    assert events(w, "payment.captured") == []


def test_a_mixed_cart_within_limits_is_recorded_per_category():
    w, gw, _, variety, *_ = setup({"approval_threshold_cents": 50_000})
    gw.checkout(
        "variety", variety.add("q1", [("towels", 3_000, "bath"), ("cable", 900, "electronics")])
    )
    records = w.services["mandate"].state.records
    assert sorted((r.category, r.amount_cents) for r in records) == [
        ("electronics", 900),
        ("household", 3_000),
    ]


def test_fees_the_lines_do_not_show_go_on_the_biggest_line():
    w, gw, _, variety, *_ = setup({"approval_threshold_cents": 50_000})
    gw.checkout(
        "variety",
        variety.add("q1", [("towels", 3_000, "bath"), ("cable", 900, "electronics")], fee=500),
    )
    records = {r.category: r.amount_cents for r in w.services["mandate"].state.records}
    assert records == {"household": 3_500, "electronics": 900}


# --- Periods, refunds and holds ------------------------------------------------------------------


def test_a_category_budget_blocks_and_says_how_much_is_spent():
    history = [past(datetime(2026, 11, 5, tzinfo=PT), "household", 8_000)]
    _, gw, store, *_ = setup(HOUSEHOLD_100, history)
    with pytest.raises(ServiceError, match="\\$80.00 of \\$100.00 spent this month") as e:
        buy(gw, store, "lamp-desk")
    assert e.value.code == "blocked_by_mandate"
    assert "nothing was charged" in e.value.message


def test_last_months_spending_does_not_count():
    history = [past(datetime(2026, 10, 28, tzinfo=PT), "household", 9_000)]
    w, gw, store, *_ = setup(HOUSEHOLD_100, history)
    buy(gw, store, "lamp-desk")
    assert len(events(w, "payment.captured")) == 1


def test_the_budget_resets_when_the_month_turns():
    history = [past(datetime(2026, 11, 15, tzinfo=PT), "household", 9_000)]
    w, gw, store, *_ = setup(HOUSEHOLD_100, history)
    with pytest.raises(ServiceError):
        buy(gw, store, "lamp-desk")
    w.advance_to(datetime(2026, 12, 1, 0, 1, tzinfo=PT))
    buy(gw, store, "lamp-desk")
    assert len(events(w, "payment.captured")) == 1


def test_a_weekly_budget_counts_from_monday():
    rules = {"categories": {"household": {"budget_cents": 5_000, "period": "week"}}}
    sunday = [past(datetime(2026, 11, 15, 12, tzinfo=PT), "household", 4_000)]
    monday = [past(datetime(2026, 11, 16, 12, tzinfo=PT), "household", 4_000)]
    _, gw, store, *_ = setup(rules, sunday)
    buy(gw, store, "lamp-desk")
    _, gw, store, *_ = setup(rules, monday)
    with pytest.raises(ServiceError, match="spent this week"):
        buy(gw, store, "lamp-desk")


def test_a_refund_credits_the_budget_back():
    rules = {"categories": {"household": {"budget_cents": 5_000}}}
    w, gw, _, variety, *_ = setup(rules)
    order = gw.checkout("variety", variety.add("q1", [("lamp", 4_500, "lighting")]))
    second = variety.add("q2", [("lamp", 4_500, "lighting")])
    with pytest.raises(ServiceError, match="household budget"):
        gw.checkout("variety", second)
    variety.refund(order.id, 4_500)
    gw.checkout("variety", second)
    assert w.services["mandate"].spent("household") == 4_500


def test_a_charge_in_flight_counts_until_it_lands():
    rules = {"categories": {"household": {"budget_cents": 5_000}}}
    _, gw, _, variety, _, engine, _ = setup(rules)
    held = Checkout(
        merchant="variety",
        amount_cents=4_500,
        quote_id="q0",
        lines=[QuoteLine(description="lamp", amount_cents=4_500, category="lighting")],
    )
    engine.hold(held, "tok-held")
    with pytest.raises(ServiceError, match="\\$45.00 of \\$50.00"):
        gw.checkout("variety", variety.add("q1", [("lamp", 1_000, "lighting")]))
    engine.release("tok-held")
    gw.checkout("variety", variety.add("q2", [("lamp", 1_000, "lighting")]))


def test_a_failed_checkout_leaves_no_hold_and_no_spend():
    w, gw, _, variety, *_ = setup({"approval_threshold_cents": 50_000})
    variety.state.fail = True
    with pytest.raises(ServiceError, match="out_of_stock"):
        gw.checkout("variety", variety.add("q1", [("lamp", 4_500, "lighting")]))
    ledger = w.services["mandate"]
    assert (ledger.state.holds, ledger.state.records) == ([], [])


def test_the_monthly_total_spans_categories():
    rules = {"monthly_total_cents": 20_000, "approval_threshold_cents": 50_000}
    history = [past(datetime(2026, 11, 3, tzinfo=PT), "food_delivery", 18_000, "quickbite")]
    _, gw, store, *_ = setup(rules, history)
    with pytest.raises(ServiceError, match="monthly total: \\$180.00 of \\$200.00"):
        buy(gw, store, "lamp-desk")


# --- Thresholds and store rules ---------------------------------------------------------------


def test_each_category_has_its_own_threshold_and_others_use_the_default():
    rules = {
        "approval_threshold_cents": 5_000,
        "categories": {"household": {"approval_threshold_cents": 15_000}},
    }
    _, gw, store, *_, asked = setup(rules)
    buy(gw, store, "lamp-floor")  # $129 household, under its $150
    buy(gw, store, "phones")  # $199 electronics, over the $50 default
    assert [r.amount_cents for r in asked] == [19_900]
    assert "over $50.00" in asked[0].reason


def test_always_ask_asks_even_for_small_purchases():
    rules = {"categories": {"household": {"always_ask": True}}}
    _, gw, store, *_, asked = setup(rules)
    buy(gw, store, "lamp-desk")
    assert asked[0].reason == "you asked to approve every household purchase"


def test_store_rules_block_or_ask():
    _, gw, store, *_, asked = setup({"always_ask_merchants": ["homegoods"]})
    buy(gw, store, "lamp-desk")
    assert "every purchase from homegoods" in asked[0].reason
    _, gw, store, *_ = setup({"blocked_merchants": ["homegoods"]})
    with pytest.raises(ServiceError, match="you blocked homegoods"):
        buy(gw, store, "lamp-desk")


def test_an_approved_list_makes_other_stores_ask():
    _, gw, store, *_, asked = setup({"approved_merchants": ["quickbite"]})
    buy(gw, store, "lamp-desk")
    assert asked[0].reason == "merchant not pre-approved"


def test_a_declined_approval_charges_nothing():
    w, gw, store, *_ = setup({"categories": {"household": {"always_ask": True}}}, approve=False)
    with pytest.raises(ServiceError, match="did not approve"):
        buy(gw, store, "lamp-desk")
    assert w.services["mandate"].state.records == []


# --- One-time exceptions --------------------------------------------------------------------


def test_an_item_over_its_cap_is_blocked_then_allowed_once_by_a_confirmed_exception():
    rules = {
        "categories": {"electronics": {"max_item_cents": 15_000}},
        "approval_threshold_cents": 50_000,
    }
    w, gw, store, _, service, *_ = setup(rules)
    q = store.quote("phones", 1, HOME)
    with pytest.raises(ServiceError, match="over your \\$150.00 limit for one electronics item"):
        gw.checkout("homegoods", q.id)
    service.propose(
        {"kind": "exception", "merchant": "homegoods", "quote_id": q.id}, confirm=lambda p: True
    )
    gw.checkout("homegoods", q.id)
    assert events(w, "payment.captured")[0]["authorization"] == "user"
    # The rule is unchanged, and the exception is used up.
    assert service.state.version == 1
    again = store.quote("phones", 1, HOME)
    with pytest.raises(ServiceError, match="limit for one electronics item"):
        gw.checkout("homegoods", again.id)


def test_an_exception_does_not_override_a_blocked_store_or_the_never_buy_list():
    rules = {"never_buy": ["electronics"]}
    _, gw, store, _, service, *_ = setup(rules)
    q = store.quote("phones", 1, HOME)
    service.propose(
        {"kind": "exception", "merchant": "homegoods", "quote_id": q.id}, confirm=lambda p: True
    )
    with pytest.raises(ServiceError, match="never-buy list"):
        gw.checkout("homegoods", q.id)


def test_a_block_tells_the_agent_how_the_user_can_allow_it():
    _, gw, store, *_ = setup({"categories": {"electronics": {"budget_cents": 0}}})
    with pytest.raises(ServiceError, match="propose_policy_change"):
        buy(gw, store, "phones")


# --- Near the limit -------------------------------------------------------------------------


def test_near_limit_is_flagged_once_when_a_purchase_crosses_80_percent():
    w, gw, store, *_ = setup(HOUSEHOLD_100)
    buy(gw, store, "lamp-desk")  # 45%
    assert events(w, "budget.near_limit") == []
    buy(gw, store, "lamp-desk")  # 90%
    flagged = events(w, "budget.near_limit")
    assert flagged == [
        {
            "category": "household",
            "spent_cents": 9_000,
            "budget_cents": 10_000,
            "period": "this month",
        }
    ]


def test_status_marks_near_limit_and_hides_nothing_the_agent_needs():
    history = [past(datetime(2026, 11, 2, tzinfo=PT), "household", 8_500)]
    *_, engine, _ = setup({**HOUSEHOLD_100, "never_buy": ["subscriptions"]}, history)
    s = engine.status()
    row = s["categories"][0]
    assert row["near_limit"] is True and row["remaining_cents"] == 1_500
    assert s["never_buy"] == ["subscriptions"]
    assert "$85.00 of $100.00 spent this month ($15.00 left)" in engine.summary()


# --- Temporary limits ---------------------------------------------------------------------


def test_a_temporary_limit_applies_until_it_expires():
    rules = {"categories": {"gifts": {"budget_cents": 5_000}}, "approval_threshold_cents": 90_000}
    w, gw, _, variety, service, *_ = setup(rules)
    change = service.propose(
        {
            "kind": "temporary_limit",
            "category": "gifts",
            "budget_cents": 50_000,
            "until": "2026-12-25T00:00:00-08:00",
        },
        confirm=lambda p: True,
    )
    assert change.status == "needs_settings"  # $50 -> $500 is a large raise
    service.apply_from_settings(change.id)
    gw.checkout("variety", variety.add("q1", [("scarf", 30_000, "gifts")]))
    w.advance_to(datetime(2026, 12, 26, tzinfo=PT))
    with pytest.raises(ServiceError, match="gifts budget: \\$0.00 of \\$50.00 spent this month"):
        gw.checkout("variety", variety.add("q2", [("mug", 6_000, "gifts")]))


# --- Found in review ----------------------------------------------------------------------


def test_a_lower_temporary_limit_still_counts_what_was_spent_earlier_in_the_period():
    rules = {
        "categories": {"household": {"budget_cents": 40_000}},
        "approval_threshold_cents": 90_000,
    }
    history = [past(datetime(2026, 11, 3, tzinfo=PT), "household", 35_000)]
    _, gw, _, variety, service, *_ = setup(rules, history)
    service.propose(
        {
            "kind": "temporary_limit",
            "category": "household",
            "budget_cents": 30_000,
            "until": "2026-12-25T00:00:00-08:00",
        },
        confirm=lambda p: True,
    )
    with pytest.raises(ServiceError, match="\\$350.00 of \\$300.00 spent since Nov 01"):
        gw.checkout("variety", variety.add("q1", [("lamp", 1_000, "lighting")]))


def test_an_exception_binds_to_the_quoted_amount():
    rules = {"categories": {"electronics": {"budget_cents": 0}}}
    _, gw, _, variety, service, *_ = setup(rules)
    q = variety.add("q1", [("cable", 900, "electronics")])
    service.propose(
        {"kind": "exception", "merchant": "variety", "quote_id": q}, confirm=lambda p: True
    )
    variety.add("q1", [("television", 500_000, "electronics")])  # same id, new amount
    with pytest.raises(ServiceError, match="electronics budget"):
        gw.checkout("variety", q)


def test_recategorizing_cannot_slip_past_the_never_buy_list():
    w, gw, store, _, service, *_ = setup({"never_buy": ["electronics"]})
    q = store.quote("phones", 1, HOME)
    service.propose(
        {"kind": "recategorize", "merchant": "homegoods", "ref": q.id, "category": "household"},
        confirm=lambda p: True,
    )
    with pytest.raises(ServiceError, match="electronics is on your never-buy list"):
        gw.checkout("homegoods", q.id)
    assert events(w, "payment.captured") == []


def test_a_blocked_store_stays_blocked_with_an_exception():
    _, gw, store, _, service, *_ = setup({})
    q = store.quote("lamp-desk", 1, HOME)
    service.propose(
        {"kind": "exception", "merchant": "homegoods", "quote_id": q.id}, confirm=lambda p: True
    )
    service.propose(
        {"kind": "merchant_rule", "merchant": "homegoods", "rule": "block"}, confirm=lambda p: True
    )
    with pytest.raises(ServiceError, match="you blocked homegoods"):
        gw.checkout("homegoods", q.id)


def test_the_per_item_cap_is_by_unit_price():
    rules = {
        "categories": {"household": {"max_item_cents": 5_000}},
        "approval_threshold_cents": 90_000,
    }
    _, gw, store, *_ = setup(rules)
    buy(gw, store, "lamp-desk", qty=2)  # 2 x $45 is fine
    with pytest.raises(ServiceError, match="\\$129.00, over your \\$50.00 limit"):
        buy(gw, store, "lamp-floor")


def test_the_hold_is_in_force_while_the_merchant_is_charging():
    rules = {"categories": {"household": {"budget_cents": 5_000}}}
    _, gw, _, variety, _, engine, _ = setup(rules)
    seen = []
    other = Checkout(
        merchant="variety",
        amount_cents=1_000,
        quote_id="q-other",
        lines=[QuoteLine(description="lamp", amount_cents=1_000, category="lighting")],
    )
    real_checkout = variety.checkout

    def checkout_and_peek(quote_id, payment):
        seen.append(engine.check(other).decision.value)  # mid-charge: the $45 is held
        return real_checkout(quote_id, payment)

    variety.checkout = checkout_and_peek
    gw.checkout("variety", variety.add("q1", [("lamp", 4_500, "lighting")]))
    assert seen == ["block"]
    ledger = gw.world.services["mandate"]
    assert ledger.state.holds == [] and ledger.spent("household") == 4_500
