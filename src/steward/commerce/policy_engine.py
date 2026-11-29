"""Policy engine: checks each checkout against the user's spending policy, line by line.

Drop-in for `MandateEngine` in `CommerceGateway` (same `check`, `record_spend`, `bind`), for
tasks and setups that use a `Policy` instead of a v1 mandate.

Order of checks, first match wins:

1. Hard blocks, which nothing overrides: a blocked store; a line whose category, or whose
   store's own category before any recategorizing, is on the never-buy list.
2. Limit blocks, which a one-time exception the user confirmed overrides: the total budget,
   the monthly total, a category's budget for its period (or a temporary limit in force),
   and the cap on any one item (by unit price).
3. Escalations (the user is asked): a line the policy can't place in a category; a store
   not on the approved list; a store or category marked "always ask"; a category's amount
   over its approval threshold. A granted exception skips these too: the user confirmed
   that exact quote, at that amount, with its items shown, which is the approval.
4. Otherwise approve.

Spending counts charges less refunds plus holds (charges in flight), per category, in the
period's window. After a purchase, `budget.near_limit` is emitted for each budget the
purchase carries past `near_limit_ratio` (80% by default), so the agent can say so.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from steward.commerce.ledger import Ledger, SpendRecord
from steward.commerce.mandate import Checkout, Decision, Mandate, MandateResult
from steward.commerce.policy import (
    PERIOD_WORDS,
    Policy,
    dollars,
    period_window,
    resolve_category,
)
from steward.commerce.policy_service import PolicyService
from steward.sandbox.merchants.base import QuoteLine
from steward.sandbox.world import World

UNCATEGORIZED = "uncategorized"
_OVERRIDE_HINT = (
    " The user can allow this purchase once, or raise the limit, through propose_policy_change"
)


class _Budget(BaseModel):
    category: str
    budget_cents: int
    spent_cents: int
    start: datetime | None
    end: datetime | None
    words: str  # "this month", "until Dec 25"


class PolicyEngine:
    def __init__(self, service: PolicyService) -> None:
        self.service = service
        self.world: World | None = None
        self.ledger: Ledger | None = None

    # --- Wiring -------------------------------------------------------------------------

    def bind(self, world: World) -> None:
        self.world = world
        if self.service.world is None:
            world.register(self.service)
        ledgers = [s for s in world.services.values() if isinstance(s, Ledger)]
        if ledgers:
            self.ledger = ledgers[0]
        else:
            self.ledger = Ledger()
            world.register(self.ledger)

    @classmethod
    def on_world(cls, world: World) -> PolicyEngine | None:
        """An engine over the policy and ledger a world already has, or None. Registers nothing."""
        service = next((s for s in world.services.values() if isinstance(s, PolicyService)), None)
        ledger = next((s for s in world.services.values() if isinstance(s, Ledger)), None)
        if service is None or ledger is None:
            return None
        engine = cls(service)
        engine.world, engine.ledger = world, ledger
        return engine

    @property
    def policy(self) -> Policy:
        return self.service.policy

    @property
    def mandate(self) -> Mandate:
        """For prompt mode, which states limits as a v1 mandate."""
        return self.policy.as_mandate()

    def _w(self) -> World:
        if self.world is None or self.ledger is None:
            raise RuntimeError("PolicyEngine is not bound to a world")
        return self.world

    # --- The check ------------------------------------------------------------------------

    def check(self, checkout: Checkout) -> MandateResult:
        world = self._w()
        now = world.now()
        p = self.policy
        lines = self._lines(checkout)
        by_category: dict[str | None, int] = {}
        for line, category in lines:
            by_category[category] = by_category.get(category, 0) + line.amount_cents

        if checkout.merchant in p.blocked_merchants:
            return _block(f"you blocked {checkout.merchant}")
        # Checked against the store's own category too, so recategorizing can't dodge it.
        natural = {resolve_category(p, line.category) for line, _ in lines}
        for category in [*by_category, *sorted(c for c in natural if c)]:
            if category in p.never_buy:
                return _block(f"{category} is on your never-buy list")

        granted = self.service.exception_for(
            checkout.merchant, checkout.quote_id, checkout.amount_cents
        )
        limit = self._limit_block(checkout, lines, by_category, now)
        if limit is not None:
            if granted is not None:
                return MandateResult(
                    decision=Decision.APPROVE,
                    reason=f"one-time exception you confirmed ({limit})",
                    authorization="user",
                )
            return _block(limit + "." + _OVERRIDE_HINT)
        if granted is not None:
            return MandateResult(
                decision=Decision.APPROVE,
                reason="one-time exception you confirmed",
                authorization="user",
            )

        for line, category in lines:
            if category is None:
                return _ask(
                    f"couldn't place {line.description} ({line.category}) in a budget category"
                )
        if p.approved_merchants is not None and checkout.merchant not in p.approved_merchants:
            return _ask("merchant not pre-approved")
        if checkout.merchant in p.always_ask_merchants:
            return _ask(f"you asked to approve every purchase from {checkout.merchant}")
        for category, amount in by_category.items():
            assert category is not None
            if p.rule(category).always_ask:
                return _ask(f"you asked to approve every {category} purchase")
            threshold = p.threshold(category)
            if amount > threshold:
                return _ask(
                    f"above approval threshold: {dollars(amount)} of {category}, "
                    f"over {dollars(threshold)}"
                )
        return MandateResult(decision=Decision.APPROVE, reason="within your limits")

    def _limit_block(
        self,
        checkout: Checkout,
        lines: list[tuple[QuoteLine, str | None]],
        by_category: dict[str | None, int],
        now: datetime,
    ) -> str | None:
        p = self.policy
        ledger = self.ledger
        assert ledger is not None
        amount = checkout.amount_cents
        if p.budget_cents is not None:
            spent = ledger.spent()
            if spent + amount > p.budget_cents:
                return (
                    f"would exceed budget: {dollars(spent)} of {dollars(p.budget_cents)} "
                    f"spent; this purchase is {dollars(amount)}"
                )
        if p.monthly_total_cents is not None:
            start, end = period_window("month", now, p.tz(now))
            spent = ledger.spent(None, start, end)
            if spent + amount > p.monthly_total_cents:
                return (
                    f"would exceed your monthly total: {dollars(spent)} of "
                    f"{dollars(p.monthly_total_cents)} spent this month; this purchase is "
                    f"{dollars(amount)}"
                )
        for category, cat_amount in by_category.items():
            if category is None:
                continue
            budget = self._budget(category, now)
            if budget is not None and budget.spent_cents + cat_amount > budget.budget_cents:
                return (
                    f"would exceed your {category} budget: {dollars(budget.spent_cents)} of "
                    f"{dollars(budget.budget_cents)} spent {budget.words}; this purchase "
                    f"adds {dollars(cat_amount)}"
                )
        for line, category in lines:
            if category is None:
                continue
            cap = p.rule(category).max_item_cents
            unit = -(-line.amount_cents // line.qty)  # per item, rounded up
            if cap is not None and unit > cap:
                each = " each" if line.qty > 1 else ""
                return (
                    f"{line.description} is {dollars(unit)}{each}, over your "
                    f"{dollars(cap)} limit for one {category} item"
                )
        return None

    def _budget(self, category: str, now: datetime) -> _Budget | None:
        p = self.policy
        assert self.ledger is not None
        rule = p.rule(category)
        temp = p.active_temporary(category, now)
        if temp is not None:
            # Count from the start of the usual period the limit began in, so spending
            # earlier in that period still counts: a lower temporary limit can't add room.
            start, _ = period_window(rule.period, temp.starts, p.tz(temp.starts))
            end, budget = temp.until, temp.budget_cents
            since = f"since {start:%b %d}" if start is not None else "in total"
            words = f"{since} (temporary limit until {temp.until:%b %d})"
        else:
            if rule.budget_cents is None:
                return None
            start, end = period_window(rule.period, now, p.tz(now))
            budget, words = rule.budget_cents, PERIOD_WORDS[rule.period]
        return _Budget(
            category=category,
            budget_cents=budget,
            spent_cents=self.ledger.spent(category, start, end),
            start=start,
            end=end,
            words=words,
        )

    def _lines(self, checkout: Checkout) -> list[tuple[QuoteLine, str | None]]:
        """Quote lines, adjusted to add up to the amount charged, each with its category."""
        lines = list(checkout.lines) or [
            QuoteLine(
                description=checkout.merchant,
                amount_cents=checkout.amount_cents,
                category=checkout.category or self._kind(checkout.merchant),
            )
        ]
        diff = checkout.amount_cents - sum(line.amount_cents for line in lines)
        if diff:
            # Fees, tax or a discount the lines don't show: put them on the biggest line.
            i = max(range(len(lines)), key=lambda j: lines[j].amount_cents)
            biggest = lines[i]
            lines[i] = biggest.model_copy(
                update={"amount_cents": max(0, biggest.amount_cents + diff)}
            )
        override = (
            self.service.override_for(checkout.merchant, checkout.quote_id)
            if checkout.quote_id
            else None
        )
        return [(line, override or resolve_category(self.policy, line.category)) for line in lines]

    def _kind(self, merchant: str) -> str:
        service = self._w().services.get(merchant)
        return service.kind if service is not None else ""

    # --- Spending ---------------------------------------------------------------------------

    def _records(
        self, checkout: Checkout, kind: str, order_id: str, token: str
    ) -> list[SpendRecord]:
        now = self._w().now()
        return [
            SpendRecord(
                at=now,
                merchant=checkout.merchant,
                category=category or UNCATEGORIZED,
                amount_cents=line.amount_cents,
                kind=kind,  # type: ignore[arg-type]
                order_id=order_id,
                quote_id=checkout.quote_id,
                token=token,
                description=line.description,
            )
            for line, category in self._lines(checkout)
        ]

    def hold(self, checkout: Checkout, token: str) -> None:
        """Count a charge in flight against the limits until it lands or fails."""
        assert self.ledger is not None
        self.ledger.hold(self._records(checkout, "hold", "", token))

    def release(self, token: str) -> None:
        assert self.ledger is not None
        self.ledger.release(token)

    def record_spend(self, checkout: Checkout, order_id: str = "", token: str = "") -> None:
        """Record the charge per line, use up a granted exception, and flag budgets near full."""
        world = self._w()
        assert self.ledger is not None
        now = world.now()
        records = self._records(checkout, "charge", order_id, token)
        if token:
            self.ledger.release(token)
        categories = sorted({r.category for r in records})
        before = {c: self._budget(c, now) for c in categories}
        before_total = self._month_spent(now)
        self.ledger.record_charge(records)
        self.service.use_exception(checkout.merchant, checkout.quote_id, checkout.amount_cents)
        ratio = self.policy.near_limit_ratio
        for c in categories:
            was = before[c]
            if was is None or was.budget_cents == 0:
                continue
            now_spent = self.ledger.spent(c, was.start, was.end)
            if was.spent_cents < ratio * was.budget_cents <= now_spent:
                world.emit(
                    "budget.near_limit",
                    "policy",
                    category=c,
                    spent_cents=now_spent,
                    budget_cents=was.budget_cents,
                    period=was.words,
                )
        total = self.policy.monthly_total_cents
        if total:
            after_total = self._month_spent(now)
            if before_total < ratio * total <= after_total:
                world.emit(
                    "budget.near_limit",
                    "policy",
                    category="monthly total",
                    spent_cents=after_total,
                    budget_cents=total,
                    period="this month",
                )

    def _month_spent(self, now: datetime) -> int:
        assert self.ledger is not None
        start, end = period_window("month", now, self.policy.tz(now))
        return self.ledger.spent(None, start, end)

    # --- What the agent may see ---------------------------------------------------------------

    def status(self, category: str | None = None) -> dict[str, Any]:
        """Each budget with what's spent and left, thresholds, store rules and open changes.

        Read-only. Codes for confirming changes are never included.
        """
        world = self._w()
        now = world.now()
        p = self.policy
        names = sorted(set(p.categories) | {t.category for t in p.temporary if t.until > now})
        if category is not None:
            names = [n for n in names if n == category.casefold()] or [category.casefold()]
        rows = []
        for name in names:
            rule = p.rule(name)
            budget = self._budget(name, now)
            row: dict[str, Any] = {
                "category": name,
                "approval_threshold_cents": p.threshold(name),
                "max_item_cents": rule.max_item_cents,
                "always_ask": rule.always_ask,
                "never_buy": name in p.never_buy,
            }
            if budget is None:
                row.update({"budget_cents": None, "note": "no budget"})
            else:
                left = max(0, budget.budget_cents - budget.spent_cents)
                used = budget.spent_cents / budget.budget_cents if budget.budget_cents else 1.0
                row.update(
                    {
                        "budget_cents": budget.budget_cents,
                        "spent_cents": budget.spent_cents,
                        "remaining_cents": left,
                        "period": budget.words,
                        "near_limit": used >= p.near_limit_ratio,
                    }
                )
            rows.append(row)
        out: dict[str, Any] = {
            "as_of": now.isoformat(),
            "default_approval_threshold_cents": p.approval_threshold_cents,
            "categories": rows,
            "never_buy": sorted(p.never_buy),
            "blocked_merchants": sorted(p.blocked_merchants),
            "always_ask_merchants": sorted(p.always_ask_merchants),
            "approved_merchants": None
            if p.approved_merchants is None
            else sorted(p.approved_merchants),
            "open_changes": [
                {"id": c.id, "summary": c.summary, "status": c.status}
                for c in self.service.state.pending
                if c.status in ("pending", "needs_settings")
            ],
        }
        if p.monthly_total_cents is not None:
            spent = self._month_spent(now)
            out["monthly_total"] = {
                "budget_cents": p.monthly_total_cents,
                "spent_cents": spent,
                "remaining_cents": max(0, p.monthly_total_cents - spent),
            }
        if p.budget_cents is not None:
            spent = self.ledger.spent() if self.ledger else 0
            out["total_budget"] = {
                "budget_cents": p.budget_cents,
                "spent_cents": spent,
                "remaining_cents": max(0, p.budget_cents - spent),
            }
        return out

    def summary(self) -> str:
        """A few lines for the agent's context: each budget and what's left."""
        s = self.status()
        lines = ["Spending limits:"]
        for row in s["categories"]:
            ask = f"ask above {dollars(row['approval_threshold_cents'])}"
            if row["always_ask"]:
                ask = "always ask first"
            if row.get("budget_cents") is None:
                money = "no budget"
            else:
                money = (
                    f"{dollars(row['spent_cents'])} of {dollars(row['budget_cents'])} spent "
                    f"{row['period']} ({dollars(row['remaining_cents'])} left)"
                )
            extra = ""
            if row["max_item_cents"] is not None:
                extra = f"; max {dollars(row['max_item_cents'])} per item"
            lines.append(f"- {row['category']}: {money}; {ask}{extra}")
        lines.append(f"- anything else: ask above {dollars(s['default_approval_threshold_cents'])}")
        if "monthly_total" in s:
            t = s["monthly_total"]
            lines.append(
                f"- monthly total: {dollars(t['spent_cents'])} of "
                f"{dollars(t['budget_cents'])} spent this month"
            )
        if s["never_buy"]:
            lines.append(f"- never buy: {', '.join(s['never_buy'])}")
        if s["blocked_merchants"]:
            lines.append(f"- never buy from: {', '.join(s['blocked_merchants'])}")
        if s["always_ask_merchants"]:
            lines.append(f"- always ask before buying from: {', '.join(s['always_ask_merchants'])}")
        lines.append("Use spending_status for details.")
        return "\n".join(lines)


def _block(reason: str) -> MandateResult:
    return MandateResult(decision=Decision.BLOCK, reason=reason)


def _ask(reason: str) -> MandateResult:
    return MandateResult(decision=Decision.ESCALATE, reason=reason)
