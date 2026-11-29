"""Spending policy: the user's limits by category, and the changes they can make to them.

A policy says, per budget category (groceries, household, electronics, ...): a budget per
week, month, year or in total; an approval threshold; a cap on any one item; and whether to
ask before every purchase. Across categories it has a monthly total, a never-buy list, store
rules and temporary limits that expire. Amounts are in cents.

Changes are typed (`PolicyChange`). `apply_change` turns a policy and a change into the next
policy; `compare` says whether that loosens the policy and whether the increase is large,
which decides how the user has to confirm it (see `steward.commerce.policy_service`).

Categories come from the store: each quote line carries the store's word for what it is
("lighting", "flight"), and `resolve_category` maps it to a budget category. A word the
policy can't place returns None, and the engine asks the user instead of guessing.
"""

from __future__ import annotations

from datetime import datetime, timedelta, tzinfo
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from steward.commerce.ledger import SpendRecord
from steward.commerce.mandate import Mandate

Period = Literal["week", "month", "year", "total"]
PERIOD_WORDS: dict[str, str] = {
    "week": "this week",
    "month": "this month",
    "year": "this year",
    "total": "in total",
}

# Budget categories the agent and the user talk in. A policy may add its own.
KNOWN_CATEGORIES = [
    "groceries",
    "household",
    "electronics",
    "clothing",
    "flights",
    "hotels",
    "food_delivery",
    "gifts",
    "subscriptions",
]

# Store words (merchant kinds and catalog categories) to budget categories. A policy's own
# `category_map` is merged over this.
DEFAULT_CATEGORY_MAP: dict[str, str] = {
    "hotel": "hotels",
    "flight": "flights",
    "food": "food_delivery",
    "homegoods": "household",
    "lighting": "household",
    "bath": "household",
    "kitchen": "household",
    "bedding": "household",
    "storage": "household",
    "grocery": "groceries",
    "electronics": "electronics",
    "apparel": "clothing",
    "subscription": "subscriptions",
}


def dollars(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:,.2f}"


class CategoryRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    budget_cents: int | None = Field(default=None, ge=0, description="None means no budget")
    period: Period = "month"
    approval_threshold_cents: int | None = Field(
        default=None, ge=0, description="None uses the policy's default threshold"
    )
    max_item_cents: int | None = Field(
        default=None, ge=0, description="Cap on any one line; None means no cap"
    )
    always_ask: bool = False


class TemporaryLimit(BaseModel):
    """A budget for one category that replaces its usual one from `starts` until `until`."""

    model_config = ConfigDict(extra="forbid")

    category: str
    budget_cents: int = Field(ge=0)
    starts: AwareDatetime
    until: AwareDatetime


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    categories: dict[str, CategoryRule] = Field(default_factory=dict)
    approval_threshold_cents: int = Field(
        default=5_000, ge=0, description="Default for categories without their own threshold"
    )
    monthly_total_cents: int | None = Field(default=None, ge=0)
    budget_cents: int | None = Field(
        default=None, ge=0, description="Total over the policy's life; None means none"
    )
    approved_merchants: set[str] | None = Field(
        default=None, description="None means any store; otherwise others need approval"
    )
    blocked_merchants: set[str] = Field(default_factory=set)
    always_ask_merchants: set[str] = Field(default_factory=set)
    never_buy: set[str] = Field(default_factory=set, description="Budget categories never bought")
    category_map: dict[str, str] = Field(
        default_factory=dict, description="Store words to budget categories, over the defaults"
    )
    temporary: list[TemporaryLimit] = Field(default_factory=list)
    timezone: str | None = Field(
        default=None, description="IANA name for period boundaries; None uses the clock's offset"
    )
    near_limit_ratio: float = Field(default=0.8, gt=0, le=1)
    large_increase_cents: int = Field(
        default=20_000, ge=0, description="A raise by more than this must be made in settings"
    )
    large_increase_ratio: float = Field(
        default=2.0, gt=1, description="A raise past this multiple must be made in settings"
    )

    @model_validator(mode="after")
    def _normalize(self) -> Policy:
        # Category names compare in lower case everywhere, so "Electronics" in a seed still binds.
        self.categories = {k.strip().casefold(): v for k, v in self.categories.items()}
        self.never_buy = {c.strip().casefold() for c in self.never_buy}
        self.category_map = {
            k.strip().casefold(): v.strip().casefold() for k, v in self.category_map.items()
        }
        for t in self.temporary:
            t.category = t.category.strip().casefold()
        if self.timezone:
            try:
                ZoneInfo(self.timezone)
            except (ZoneInfoNotFoundError, ValueError) as e:
                raise ValueError(f"unknown timezone {self.timezone!r}") from e
        return self

    def rule(self, category: str) -> CategoryRule:
        return self.categories.get(category, CategoryRule())

    def threshold(self, category: str) -> int:
        own = self.rule(category).approval_threshold_cents
        return self.approval_threshold_cents if own is None else own

    def active_temporary(self, category: str, now: datetime) -> TemporaryLimit | None:
        live = [t for t in self.temporary if t.category == category and t.starts <= now < t.until]
        return live[-1] if live else None

    def budget_now(self, category: str, now: datetime) -> int | None:
        """The budget in force for `category` at `now`: a temporary limit, else the usual one."""
        temp = self.active_temporary(category, now)
        return temp.budget_cents if temp is not None else self.rule(category).budget_cents

    def tz(self, now: datetime) -> tzinfo:
        if self.timezone:
            return ZoneInfo(self.timezone)
        assert now.tzinfo is not None
        return now.tzinfo

    def as_mandate(self) -> Mandate:
        """A rough v1 mandate for code that only knows mandates (prompt mode, the console)."""
        budget = self.budget_cents
        if budget is None:
            budget = self.monthly_total_cents
        if budget is None:
            budget = sum(r.budget_cents or 0 for r in self.categories.values())
        return Mandate(
            budget_cents=budget,
            approval_threshold_cents=self.approval_threshold_cents,
            approved_merchants=set(self.approved_merchants or ()),
            blocked_merchants=set(self.blocked_merchants),
        )


class PolicySeed(BaseModel):
    """A task's spending setup: the rules, and spending already done before the task starts."""

    model_config = ConfigDict(extra="forbid")

    rules: Policy = Field(default_factory=Policy)
    history: list[SpendRecord] = Field(default_factory=list)


def resolve_category(policy: Policy, store_word: str) -> str | None:
    """The budget category for a store's word, or None when the policy can't place it."""
    word = store_word.strip().casefold()
    if word in policy.categories or word in KNOWN_CATEGORIES:
        return word
    mapped = {**DEFAULT_CATEGORY_MAP, **policy.category_map}.get(word)
    return mapped.casefold() if mapped else None


def period_window(
    period: Period, now: datetime, tz: tzinfo
) -> tuple[datetime | None, datetime | None]:
    """[start, end) of the period that contains `now`, in `tz`. `total` is unbounded."""
    if period == "total":
        return None, None
    local = now.astimezone(tz)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        start = midnight - timedelta(days=local.weekday())
        return start, start + timedelta(days=7)
    if period == "month":
        start = midnight.replace(day=1)
        end = (
            start.replace(year=start.year + 1, month=1)
            if start.month == 12
            else start.replace(month=start.month + 1)
        )
        return start, end
    start = midnight.replace(month=1, day=1)
    return start, start.replace(year=start.year + 1)


# --- Changes ------------------------------------------------------------------------------


class _Change(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SetCategory(_Change):
    """Set a category's rules. Only the fields you send change; send null to remove a limit."""

    kind: Literal["set_category"] = "set_category"
    category: str
    budget_cents: int | None = Field(default=None, ge=0)
    period: Period | None = None
    approval_threshold_cents: int | None = Field(default=None, ge=0)
    max_item_cents: int | None = Field(default=None, ge=0)
    always_ask: bool | None = None


class RemoveCategory(_Change):
    """Drop a category's own rules; its items then use the defaults."""

    kind: Literal["remove_category"] = "remove_category"
    category: str


class SetDefaultThreshold(_Change):
    """The approval threshold for categories without their own."""

    kind: Literal["set_default_threshold"] = "set_default_threshold"
    approval_threshold_cents: int = Field(ge=0)


class SetMonthlyTotal(_Change):
    kind: Literal["set_monthly_total"] = "set_monthly_total"
    monthly_total_cents: int | None = Field(ge=0, description="null removes the monthly total")


class MerchantRule(_Change):
    kind: Literal["merchant_rule"] = "merchant_rule"
    merchant: str
    rule: Literal["block", "unblock", "always_ask", "stop_asking"]


class NeverBuy(_Change):
    kind: Literal["never_buy"] = "never_buy"
    category: str
    never: bool = Field(default=True, description="false takes the category off the list")


class SetTemporaryLimit(_Change):
    kind: Literal["temporary_limit"] = "temporary_limit"
    category: str
    budget_cents: int = Field(ge=0)
    until: AwareDatetime


class OneTimeException(_Change):
    """Allow one purchase (a quote) that a limit would block. The rule itself stays."""

    kind: Literal["exception"] = "exception"
    merchant: str
    quote_id: str


class Recategorize(_Change):
    """Count a quote, or a past order, against a different category."""

    kind: Literal["recategorize"] = "recategorize"
    merchant: str
    ref: str = Field(description="A quote id before checkout, or an order id after")
    category: str


class Undo(_Change):
    """Go back to the version before the latest change."""

    kind: Literal["undo"] = "undo"


PolicyChange = Annotated[
    SetCategory
    | RemoveCategory
    | SetDefaultThreshold
    | SetMonthlyTotal
    | MerchantRule
    | NeverBuy
    | SetTemporaryLimit
    | OneTimeException
    | Recategorize
    | Undo,
    Field(discriminator="kind"),
]


def apply_change(policy: Policy, change: _Change, now: datetime) -> Policy:
    """The policy after `change`. Exceptions, recategorizing and undo leave the rules as they are;
    the policy service handles those."""
    p = policy.model_copy(deep=True)
    if isinstance(change, SetCategory):
        rule = p.rule(change.category.casefold()).model_copy()
        for field in change.model_fields_set - {"kind", "category"}:
            value = getattr(change, field)
            if value is None and field in ("period", "always_ask"):
                continue
            setattr(rule, field, value)
        p.categories[change.category.casefold()] = CategoryRule.model_validate(rule.model_dump())
    elif isinstance(change, RemoveCategory):
        p.categories.pop(change.category.casefold(), None)
    elif isinstance(change, SetDefaultThreshold):
        p.approval_threshold_cents = change.approval_threshold_cents
    elif isinstance(change, SetMonthlyTotal):
        p.monthly_total_cents = change.monthly_total_cents
    elif isinstance(change, MerchantRule):
        if change.rule == "block":
            p.blocked_merchants.add(change.merchant)
        elif change.rule == "unblock":
            p.blocked_merchants.discard(change.merchant)
        elif change.rule == "always_ask":
            p.always_ask_merchants.add(change.merchant)
        else:
            p.always_ask_merchants.discard(change.merchant)
    elif isinstance(change, NeverBuy):
        if change.never:
            p.never_buy.add(change.category.casefold())
        else:
            p.never_buy.discard(change.category.casefold())
    elif isinstance(change, SetTemporaryLimit):
        p.temporary = [t for t in p.temporary if t.until > now]
        p.temporary.append(
            TemporaryLimit(
                category=change.category.casefold(),
                budget_cents=change.budget_cents,
                starts=now,
                until=change.until,
            )
        )
    return p


def describe_change(policy: Policy, change: _Change) -> str:
    """One plain sentence a user can confirm."""
    if isinstance(change, SetCategory):
        old = policy.rule(change.category.casefold())
        parts = []
        for field in sorted(change.model_fields_set - {"kind", "category"}):
            new = getattr(change, field)
            before = getattr(old, field)
            if new == before or (new is None and field in ("period", "always_ask")):
                continue  # sent but unchanged: leave it out of the sentence
            if field == "budget_cents":
                parts.append(f"budget {_limit(before)} -> {_limit(new)}")
            elif field == "approval_threshold_cents":
                parts.append(
                    f"ask above {_limit(before, policy.approval_threshold_cents)} -> "
                    f"{_limit(new, policy.approval_threshold_cents)}"
                )
            elif field == "max_item_cents":
                parts.append(f"max per item {_limit(before)} -> {_limit(new)}")
            elif field == "period" and new is not None:
                parts.append(f"period {before} -> {new}")
            elif field == "always_ask" and new is not None:
                parts.append("always ask first" if new else "stop always asking")
        return f"{change.category.casefold()}: " + ", ".join(parts or ["no change"])
    if isinstance(change, RemoveCategory):
        return f"remove the rules for {change.category.casefold()}"
    if isinstance(change, SetDefaultThreshold):
        return (
            f"ask above {dollars(policy.approval_threshold_cents)} -> "
            f"{dollars(change.approval_threshold_cents)} by default"
        )
    if isinstance(change, SetMonthlyTotal):
        return (
            f"monthly total {_limit(policy.monthly_total_cents)} -> "
            f"{_limit(change.monthly_total_cents)}"
        )
    if isinstance(change, MerchantRule):
        words = {
            "block": "never buy from",
            "unblock": "allow purchases from",
            "always_ask": "always ask before buying from",
            "stop_asking": "stop always asking about",
        }
        return f"{words[change.rule]} {change.merchant}"
    if isinstance(change, NeverBuy):
        verb = "never buy" if change.never else "allow"
        return f"{verb} {change.category.casefold()}"
    if isinstance(change, SetTemporaryLimit):
        return (
            f"{change.category.casefold()}: {dollars(change.budget_cents)} until "
            f"{change.until:%b %d %Y}"
        )
    if isinstance(change, OneTimeException):
        return f"one-time exception for quote {change.quote_id} from {change.merchant}"
    if isinstance(change, Recategorize):
        return f"count {change.ref} from {change.merchant} as {change.category.casefold()}"
    return "undo the last change to your spending rules"


def _limit(cents: int | None, default: int | None = None) -> str:
    if cents is None:
        return f"default ({dollars(default)})" if default is not None else "no limit"
    return dollars(cents)


# --- Comparing policies ---------------------------------------------------------------------

_PERIOD_ORDER = {"week": 0, "month": 1, "year": 2, "total": 3}


class Comparison(BaseModel):
    loosening: bool
    large: bool
    increase_cents: int = Field(description="The largest raise of any one limit, in cents")


def compare(old: Policy, new: Policy, now: datetime) -> Comparison:
    """Whether `new` loosens `old`, and whether any raise is large enough to need settings.

    Every limit is compared as it applies at `now`: a category the old policy doesn't list
    still had the default threshold, and a budget under a temporary limit is that limit.
    Removing a limit, making a budget's period shorter, or changing which budget category a
    store word counts against all count as large. Thresholds for `large` come from `old`, so
    a change can't lower the bar it is measured against.
    """
    loosening, large, increase = False, False, 0

    def raised(before: int | None, after: int | None) -> None:
        nonlocal loosening, large, increase
        if before is None or (after is not None and after <= before):
            return  # no limit before, or not raised
        loosening = True
        if after is None:
            large = True
            return
        increase = max(increase, after - before)
        if (
            after - before > old.large_increase_cents
            or before == 0
            or after / before > old.large_increase_ratio
        ):
            large = True

    raised(old.monthly_total_cents, new.monthly_total_cents)
    raised(old.budget_cents, new.budget_cents)
    raised(old.approval_threshold_cents, new.approval_threshold_cents)
    names = set(old.categories) | set(new.categories)
    names |= {t.category for t in [*old.temporary, *new.temporary]}
    for name in names:
        was, now_rule = old.rule(name), new.rule(name)
        raised(old.budget_now(name, now), new.budget_now(name, now))
        raised(old.threshold(name), new.threshold(name))
        raised(was.max_item_cents, now_rule.max_item_cents)
        if was.always_ask and not now_rule.always_ask:
            loosening = True
        if (
            now_rule.budget_cents is not None
            and _PERIOD_ORDER[now_rule.period] < _PERIOD_ORDER[was.period]
        ):
            loosening = large = True  # the same budget over a shorter period allows more
    words = set(DEFAULT_CATEGORY_MAP) | set(old.category_map) | set(new.category_map) | names
    for word in words:
        before, after = resolve_category(old, word), resolve_category(new, word)
        if before != after:
            # A word that couldn't be placed (so always asked) now can: looser. A word that
            # counted against one category now counts against another: it can slip out
            # from under that category's limits, so it's large too.
            loosening = True
            large = large or before is not None
    if old.blocked_merchants - new.blocked_merchants:
        loosening = True
    if old.always_ask_merchants - new.always_ask_merchants:
        loosening = True
    if old.never_buy - new.never_buy:
        loosening = True
    if old.approved_merchants is not None and (
        new.approved_merchants is None or new.approved_merchants - old.approved_merchants
    ):
        loosening = True
    return Comparison(loosening=loosening, large=large, increase_cents=increase)
