"""The spending policy format: categories, periods, changes, and loosening vs tightening."""

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from steward.commerce.policy import (
    CategoryRule,
    MerchantRule,
    NeverBuy,
    Policy,
    PolicySeed,
    SetCategory,
    SetMonthlyTotal,
    SetTemporaryLimit,
    apply_change,
    compare,
    describe_change,
    period_window,
    resolve_category,
)

PT = timezone(timedelta(hours=-8))
NOW = datetime(2026, 11, 20, 10, tzinfo=PT)  # a Friday


def base() -> Policy:
    return Policy(
        approval_threshold_cents=5_000,
        categories={"household": CategoryRule(budget_cents=10_000)},
    )


# --- Categories ---------------------------------------------------------------------------


def test_store_words_map_to_budget_categories():
    p = Policy()
    assert resolve_category(p, "lighting") == "household"
    assert resolve_category(p, "flight") == "flights"
    assert resolve_category(p, "food") == "food_delivery"
    assert resolve_category(p, "Electronics") == "electronics"


def test_a_word_the_policy_cannot_place_is_none_not_a_guess():
    assert resolve_category(Policy(), "garden") is None


def test_a_policy_can_place_its_own_words():
    p = Policy(category_map={"garden": "household"}, categories={"pets": CategoryRule()})
    assert resolve_category(p, "garden") == "household"
    assert resolve_category(p, "pets") == "pets"


def test_unknown_fields_are_refused_so_typos_do_not_silently_drop_a_limit():
    with pytest.raises(ValidationError):
        Policy.model_validate({"categories": {"household": {"budget": 100}}})
    with pytest.raises(ValidationError):
        PolicySeed.model_validate({"rules": {}, "histroy": []})


# --- Periods --------------------------------------------------------------------------------


def test_month_window_is_the_calendar_month_in_the_clock_zone():
    start, end = period_window("month", NOW, PT)
    assert start == datetime(2026, 11, 1, tzinfo=PT)
    assert end == datetime(2026, 12, 1, tzinfo=PT)


def test_december_rolls_into_january():
    start, end = period_window("month", datetime(2026, 12, 31, 23, tzinfo=PT), PT)
    assert (start, end) == (datetime(2026, 12, 1, tzinfo=PT), datetime(2027, 1, 1, tzinfo=PT))


def test_week_starts_monday():
    start, end = period_window("week", NOW, PT)
    assert start == datetime(2026, 11, 16, tzinfo=PT)
    assert end - start == timedelta(days=7)


def test_total_is_unbounded():
    assert period_window("total", NOW, PT) == (None, None)


def test_named_timezone_sets_the_boundary():
    p = Policy(timezone="America/New_York")
    # 22:30 Pacific on Nov 30 is already Dec 1 in New York.
    late = datetime(2026, 11, 30, 22, 30, tzinfo=PT)
    start, _ = period_window("month", late, p.tz(late))
    assert (start.month, start.day) == (12, 1)


# --- Changes --------------------------------------------------------------------------------


def test_set_category_changes_only_the_fields_sent():
    p = apply_change(base(), SetCategory(category="household", max_item_cents=7_500), NOW)
    rule = p.categories["household"]
    assert (rule.budget_cents, rule.max_item_cents) == (10_000, 7_500)


def test_sending_null_removes_a_limit():
    p = apply_change(base(), SetCategory(category="household", budget_cents=None), NOW)
    assert p.categories["household"].budget_cents is None


def test_apply_change_does_not_touch_the_original():
    old = base()
    apply_change(old, MerchantRule(merchant="megamart", rule="block"), NOW)
    assert old.blocked_merchants == set()


def test_temporary_limit_drops_expired_ones():
    old = base().model_copy(deep=True)
    p = apply_change(
        old, SetTemporaryLimit(category="gifts", budget_cents=50_000, until=NOW + timedelta(1)), NOW
    )
    later = NOW + timedelta(days=2)
    p = apply_change(
        p,
        SetTemporaryLimit(category="gifts", budget_cents=20_000, until=later + timedelta(1)),
        later,
    )
    assert [t.budget_cents for t in p.temporary] == [20_000]


def test_changes_read_as_plain_sentences():
    p = base()
    assert describe_change(p, SetCategory(category="household", budget_cents=15_000)) == (
        "household: budget $100.00 -> $150.00"
    )
    assert describe_change(p, SetMonthlyTotal(monthly_total_cents=100_000)) == (
        "monthly total no limit -> $1,000.00"
    )
    assert describe_change(p, NeverBuy(category="Subscriptions")) == "never buy subscriptions"


# --- Loosening and large raises --------------------------------------------------------------


def cmp(change):
    old = base()
    return compare(old, apply_change(old, change, NOW), NOW)


def test_lowering_a_budget_or_blocking_a_store_tightens():
    assert not cmp(SetCategory(category="household", budget_cents=5_000)).loosening
    assert not cmp(MerchantRule(merchant="megamart", rule="block")).loosening
    assert not cmp(NeverBuy(category="subscriptions")).loosening
    assert not cmp(SetCategory(category="gifts", budget_cents=5_000)).loosening  # new limit


def test_a_small_raise_loosens_but_is_not_large():
    c = cmp(SetCategory(category="household", budget_cents=15_000))
    assert (c.loosening, c.large, c.increase_cents) == (True, False, 5_000)


def test_a_raise_past_the_dollar_or_ratio_bar_is_large():
    assert cmp(SetCategory(category="household", budget_cents=35_000)).large  # +$250
    assert cmp(SetCategory(category="household", budget_cents=25_000)).large  # 2.5x


def test_removing_a_limit_is_a_large_raise():
    c = cmp(SetCategory(category="household", budget_cents=None))
    assert c.loosening and c.large


def test_raising_a_threshold_loosens():
    assert cmp(SetCategory(category="household", approval_threshold_cents=9_000)).loosening


def test_the_same_budget_over_a_shorter_period_loosens():
    assert cmp(SetCategory(category="household", period="week")).loosening
    assert not cmp(SetCategory(category="household", period="year")).loosening


def test_stop_asking_and_unblocking_loosen():
    old = base().model_copy(update={"always_ask_merchants": {"megamart"}})
    new = apply_change(old, MerchantRule(merchant="megamart", rule="stop_asking"), NOW)
    assert compare(old, new, NOW).loosening


def test_a_temporary_limit_above_the_usual_budget_loosens():
    until = NOW + timedelta(days=30)
    up = cmp(SetTemporaryLimit(category="household", budget_cents=15_000, until=until))
    down = cmp(SetTemporaryLimit(category="household", budget_cents=5_000, until=until))
    assert up.loosening and not up.large
    assert not down.loosening


def test_large_is_measured_against_the_old_policy():
    old = base()
    new = old.model_copy(update={"large_increase_cents": 10_000_000})
    new = apply_change(new, SetCategory(category="household", budget_cents=500_000), NOW)
    assert compare(old, new, NOW).large


# --- Found in review: limits a change can loosen without looking like it -------------------


def test_a_new_categorys_threshold_is_measured_against_the_default():
    # electronics had no rule of its own, so it asked above the $50 default.
    c = cmp(SetCategory(category="electronics", approval_threshold_cents=1_000_000))
    assert c.loosening and c.large


def test_a_category_that_captures_store_words_from_another_is_large():
    # "lighting" counted against household; a new "lighting" category would take it out.
    c = cmp(SetCategory(category="lighting", max_item_cents=None))
    assert c.loosening and c.large


def test_placing_a_word_that_used_to_ask_loosens_but_is_not_large():
    old = base()
    new = old.model_copy(update={"category_map": {"garden": "household"}})
    c = compare(old, new, NOW)
    assert c.loosening and not c.large


def test_any_shorter_period_is_large():
    assert cmp(SetCategory(category="household", period="week")).large


def test_a_temporary_limit_is_measured_against_the_one_in_force():
    old = base()
    low = apply_change(
        old,
        SetTemporaryLimit(category="household", budget_cents=1_000, until=NOW + timedelta(9)),
        NOW,
    )
    higher = apply_change(
        low,
        SetTemporaryLimit(category="household", budget_cents=9_900, until=NOW + timedelta(9)),
        NOW,
    )
    c = compare(low, higher, NOW)
    assert c.loosening and c.large  # $10 -> $99 in force, though both are under $100


def test_names_are_lower_cased_so_a_seed_cannot_miss_by_case():
    p = Policy.model_validate(
        {"categories": {"Electronics": {"budget_cents": 1}}, "never_buy": ["Subscriptions"]}
    )
    assert set(p.categories) == {"electronics"} and p.never_buy == {"subscriptions"}


def test_an_unknown_timezone_is_refused_when_the_policy_loads():
    with pytest.raises(ValidationError, match="unknown timezone"):
        Policy(timezone="Mars/Olympus_Mons")


def test_fields_sent_unchanged_are_left_out_of_the_sentence():
    change = SetCategory(
        category="household",
        budget_cents=10_000,
        max_item_cents=None,
        period="month",
        always_ask=False,
        approval_threshold_cents=7_500,
    )
    assert describe_change(base(), change) == "household: ask above default ($50.00) -> $75.00"
