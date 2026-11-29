"""Policy service: the user's spending rules on the world, and the only way to change them.

The agent can only propose. `propose` records a pending change and sends the user a
confirmation; the change applies only when the user confirms through something the agent
doesn't control:

- in the sandbox, the simulated user's `approve` (wired by `user_confirmer`);
- over text, `handle_reply`, plain code that reads the user's reply before the agent does.
  Loosening needs "YES <code>"; tightening also accepts a plain "YES".
- a large increase can't be confirmed by text at all: it waits for `apply_from_settings`,
  the settings page.

A rule change is checked against the version it was proposed on: if the rules changed in
between, it goes `stale` instead of applying, so a confirmation always means what the user
was shown. Proposals expire after `PENDING_TTL`.

A one-time exception is for one existing quote at its quoted amount: the service reads the
amount and items from the store when proposing, shows them to the user, and the exception
matches only that quote at that amount, until it is used or `EXCEPTION_TTL` passes.

Every applied change is a new entry in `versions` (rule changes) or in `exceptions` /
`overrides` (one purchase), and every proposal stays in `pending` with its outcome, so the
history says who changed what, when and how. Events: `policy.change_proposed`,
`policy.change_applied`, `policy.change_declined`, `policy.change_stale`, and
`policy.confirmation` (kind `confirm` or `notify`) with the text the user is sent.
"""

from __future__ import annotations

import random
import re
import secrets
from collections.abc import Callable
from datetime import timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter

from steward.commerce.ledger import Ledger
from steward.commerce.policy import (
    OneTimeException,
    Policy,
    PolicyChange,
    Recategorize,
    Undo,
    apply_change,
    compare,
    describe_change,
    dollars,
)
from steward.commerce.store import StateStore
from steward.sandbox.merchants.base import Merchant
from steward.sandbox.world import Service, ServiceError, World

Status = Literal["pending", "applied", "declined", "needs_settings", "stale", "expired"]
_OPEN = ("pending", "needs_settings")
_CHANGE = TypeAdapter(PolicyChange)
PENDING_TTL = timedelta(days=1)
EXCEPTION_TTL = timedelta(days=1)
CODE_DIGITS = 6


class PolicyVersion(BaseModel):
    version: int
    at: AwareDatetime
    channel: str = Field(description="setup, user (confirmed), text, or settings")
    change_id: str = ""
    summary: str
    policy: Policy


class PendingChange(BaseModel):
    id: str
    at: AwareDatetime
    kind: str
    change: PolicyChange
    summary: str
    loosening: bool
    large: bool
    increase_cents: int = 0
    amount_cents: int | None = Field(default=None, description="For an exception: the quote")
    base_version: int = Field(description="The rules version this was proposed against")
    expires_at: AwareDatetime
    code: str = Field(description="Shown only to the user; never returned to the agent")
    status: Status = "pending"
    decided_at: AwareDatetime | None = None
    channel: str = ""


class GrantedException(BaseModel):
    change_id: str
    merchant: str
    quote_id: str
    amount_cents: int
    granted_at: AwareDatetime
    expires_at: AwareDatetime
    used_at: AwareDatetime | None = None


class CategoryOverride(BaseModel):
    change_id: str
    merchant: str
    ref: str
    category: str
    at: AwareDatetime


class PolicyState(BaseModel):
    policy: Policy = Field(default_factory=Policy)
    version: int = 0
    versions: list[PolicyVersion] = Field(default_factory=list)
    pending: list[PendingChange] = Field(default_factory=list)
    exceptions: list[GrantedException] = Field(default_factory=list)
    overrides: list[CategoryOverride] = Field(default_factory=list)
    next_id: int = 1


Confirmer = Callable[[PendingChange], bool]
_YES_CODE = re.compile(rf"YES\s+(\d{{{CODE_DIGITS}}})")


def secure_codes(_n: int) -> str:
    """Unguessable confirmation codes, the default."""
    return f"{secrets.randbelow(10**CODE_DIGITS):0{CODE_DIGITS}d}"


def sandbox_codes(name: str) -> Callable[[int], str]:
    """Repeatable codes for tests that want them. Never use these outside the sandbox."""
    return lambda n: f"{random.Random(f'{name}:{n}').randrange(10**CODE_DIGITS):0{CODE_DIGITS}d}"


class PolicyService(Service):
    """Snapshot key `policy`: the current rules, their versions and every proposal."""

    kind = "policy"
    State = PolicyState
    state: PolicyState

    def __init__(
        self,
        seed: dict | None = None,
        name: str | None = None,
        store: StateStore | None = None,
        codes: Callable[[int], str] | None = None,
    ) -> None:
        super().__init__(seed, name)
        self.store = store
        self.codes = codes or secure_codes

    def attach(self, world: World) -> None:
        super().attach(world)
        if self.store is not None:
            saved = self.store.get(self.name)
            if saved is not None:
                self.load_state(saved)
        if not self.state.versions:
            self.state.version = 1
            self.state.versions.append(
                PolicyVersion(
                    version=1,
                    at=world.now(),
                    channel="setup",
                    summary="starting rules",
                    policy=self.state.policy.model_copy(deep=True),
                )
            )
            self._save()

    def reset(self, policy: Policy) -> None:
        """Start over from `policy` as version 1, with no proposals: a chat turn on a copy of
        the user's saved rules (`RulesBook.seed`), whose outcome `RulesBook.absorb` brings back."""
        next_id = self.state.next_id  # ids stay unique across turns, so old cards can't match
        self.state = PolicyState(policy=policy.model_copy(deep=True), next_id=next_id)
        self.state.version = 1
        self.state.versions.append(
            PolicyVersion(
                version=1,
                at=self.w.now(),
                channel="setup",
                summary="your saved rules",
                policy=policy.model_copy(deep=True),
            )
        )
        self._save()

    @property
    def policy(self) -> Policy:
        return self.state.policy

    # --- Proposing and confirming ----------------------------------------------------------

    def propose(
        self, change: PolicyChange | dict, confirm: Confirmer | None = None
    ) -> PendingChange:
        """Record a proposed change and ask the user to confirm it. Changes nothing by itself.

        With `confirm`, the answer comes back at once (the sandbox). Without it, the change
        waits for `handle_reply` or `apply_from_settings`. An exception for a quote the store
        doesn't have open raises `ServiceError`.
        """
        pending = self._new_pending(change)
        self.state.pending.append(pending)
        self.emit(
            "policy.change_proposed",
            id=pending.id,
            kind=pending.kind,
            summary=pending.summary,
            loosening=pending.loosening,
            large=pending.large,
        )
        if pending.large:
            pending.status = "needs_settings"
            self._tell(
                pending,
                "notify",
                f"Steward proposed a change to your spending rules: {pending.summary}. It's a "
                "large increase, so it can only be made on the settings page.",
            )
            self._save()
            return pending
        reply = f"YES {pending.code}" if pending.loosening else "YES"
        self._tell(
            pending,
            "confirm",
            f"Change your spending rules: {pending.summary}. Reply {reply} to confirm.",
        )
        self._save()
        if confirm is not None:
            if confirm(pending):
                self._apply(pending, "user")
            else:
                self._decline(pending, "user")
        return pending

    def apply_direct(self, change: PolicyChange | dict, channel: str = "settings") -> PendingChange:
        """A change the user makes themselves, on a surface the agent can't reach (the
        settings page). It applies at once, large or not, and is logged like any other.
        One-time exceptions are for a purchase in progress, so they aren't made here."""
        pending = self._new_pending(change)
        if isinstance(pending.change, OneTimeException):
            raise ServiceError("not_here", "one-time exceptions are confirmed at checkout")
        self.state.pending.append(pending)
        self._apply(pending, channel)
        return pending

    def replay(self, change: PolicyChange | dict, channel: str) -> PendingChange:
        """Apply a change the user already confirmed elsewhere (in a chat, on a copy of these
        rules), re-checked against the rules as they are now. If it now counts as large, it
        waits for the settings page instead of applying."""
        pending = self._new_pending(change)
        self.state.pending.append(pending)
        if pending.large:
            pending.status = "needs_settings"
            self.emit(
                "policy.change_proposed",
                id=pending.id,
                kind=pending.kind,
                summary=pending.summary,
                loosening=pending.loosening,
                large=True,
            )
            self._save()
            return pending
        self._apply(pending, channel)
        return pending

    def handle_reply(self, text: str, channel: str = "text") -> PendingChange | None:
        """Apply the open change this reply confirms, if any. Run before the agent sees a reply.

        "YES 123456" confirms the open change with that code. A plain "YES" confirms only when
        exactly one change is open and it tightens the rules. A large change never matches.
        Anything else returns None and should go to the agent as an ordinary message.
        """
        said = " ".join(text.strip().upper().split())
        open_ = [p for p in self.state.pending if self._still_open(p) and p.status == "pending"]
        if m := _YES_CODE.fullmatch(said):
            hits = [p for p in open_ if p.code == m.group(1)]
        elif said in ("YES", "Y") and len(open_) == 1:
            hits = [p for p in open_ if not p.loosening]
        else:
            hits = []
        if len(hits) != 1 or not self._apply(hits[0], channel):
            return None
        return hits[0]

    def apply_from_settings(self, change_id: str) -> PendingChange:
        """The settings page: the user applies a proposed change there, large or not."""
        pending = self._find(change_id)
        if not self._still_open(pending):
            raise ServiceError("not_open", f"change {change_id} is {pending.status}")
        if not self._apply(pending, "settings"):
            raise ServiceError("stale", f"the rules changed after {change_id} was proposed")
        return pending

    def decline(self, change_id: str) -> PendingChange:
        pending = self._find(change_id)
        if self._still_open(pending):
            self._decline(pending, "user")
        return pending

    def open_changes(self) -> list[PendingChange]:
        """Proposals still waiting for the user (pending, or waiting for settings)."""
        return [p for p in self.state.pending if self._still_open(p)]

    # --- What the engine asks -------------------------------------------------------------

    def exception_for(
        self, merchant: str, quote_id: str, amount_cents: int
    ) -> GrantedException | None:
        """The unused, unexpired exception for exactly this quote at exactly this amount."""
        now = self.w.now()
        for e in self.state.exceptions:
            if (
                e.merchant == merchant
                and e.quote_id == quote_id
                and e.amount_cents == amount_cents
                and e.used_at is None
                and now < e.expires_at
            ):
                return e
        return None

    def use_exception(self, merchant: str, quote_id: str, amount_cents: int) -> None:
        e = self.exception_for(merchant, quote_id, amount_cents)
        if e is not None:
            e.used_at = self.w.now()
            self._save()

    def override_for(self, merchant: str, ref: str) -> str | None:
        for o in reversed(self.state.overrides):
            if o.merchant == merchant and o.ref == ref:
                return o.category
        return None

    # --- Internals --------------------------------------------------------------------------

    def _new_pending(self, change: PolicyChange | dict) -> PendingChange:
        change = _CHANGE.validate_python(change)
        now = self.w.now()
        amount, summary = None, describe_change(self.policy, change)
        if isinstance(change, OneTimeException):
            amount, items = self._quote(change.merchant, change.quote_id)
            summary = (
                f"one-time exception: {dollars(amount)} at {change.merchant} for {items} "
                f"(quote {change.quote_id})"
            )
        n = self.state.next_id
        self.state.next_id += 1
        cmp = compare(self.policy, self._policy_after(change), now)
        one_purchase = isinstance(change, (OneTimeException, Recategorize))
        return PendingChange(
            id=f"pc-{n}",
            at=now,
            kind=change.kind,
            change=change,
            summary=summary,
            loosening=cmp.loosening or one_purchase,
            large=cmp.large,
            increase_cents=amount if amount is not None else cmp.increase_cents,
            amount_cents=amount,
            base_version=self.state.version,
            expires_at=now + PENDING_TTL,
            code=self.codes(n),
        )

    def _quote(self, merchant_name: str, quote_id: str) -> tuple[int, str]:
        merchant = self.w.services.get(merchant_name)
        if not isinstance(merchant, Merchant):
            raise ServiceError("unknown_merchant", f"no merchant named {merchant_name!r}")
        amount = merchant.quote_amount(quote_id)  # raises for an unknown or expired quote
        items = ", ".join(line.description for line in merchant.quote_lines(quote_id))
        return amount, items or "this purchase"

    def _policy_after(self, change: PolicyChange) -> Policy:
        if isinstance(change, Undo):
            if len(self.state.versions) < 2:
                return self.policy
            return self.state.versions[-2].policy
        return apply_change(self.policy, change, self.w.now())

    def _still_open(self, pending: PendingChange) -> bool:
        if pending.status in _OPEN and self.w.now() >= pending.expires_at:
            pending.status = "expired"
            self._save()
        return pending.status in _OPEN

    def _apply(self, pending: PendingChange, channel: str) -> bool:
        """Apply `pending`. False, and status `stale`, if a rule change no longer fits."""
        now = self.w.now()
        change = pending.change
        rule_change = not isinstance(change, (OneTimeException, Recategorize))
        if rule_change and pending.base_version != self.state.version:
            pending.status = "stale"
            pending.decided_at = now
            self.emit("policy.change_stale", id=pending.id, kind=pending.kind)
            self._save()
            return False
        if isinstance(change, OneTimeException):
            assert pending.amount_cents is not None
            self.state.exceptions.append(
                GrantedException(
                    change_id=pending.id,
                    merchant=change.merchant,
                    quote_id=change.quote_id,
                    amount_cents=pending.amount_cents,
                    granted_at=now,
                    expires_at=now + EXCEPTION_TTL,
                )
            )
        elif isinstance(change, Recategorize):
            category = change.category.casefold()
            self.state.overrides.append(
                CategoryOverride(
                    change_id=pending.id,
                    merchant=change.merchant,
                    ref=change.ref,
                    category=category,
                    at=now,
                )
            )
            for service in self.w.services.values():
                if isinstance(service, Ledger):
                    service.recategorize(change.merchant, change.ref, category)
        else:
            self.state.policy = self._policy_after(change).model_copy(deep=True)
            self.state.version += 1
            self.state.versions.append(
                PolicyVersion(
                    version=self.state.version,
                    at=now,
                    channel=channel,
                    change_id=pending.id,
                    summary=pending.summary,
                    policy=self.state.policy.model_copy(deep=True),
                )
            )
        pending.status = "applied"
        pending.decided_at = now
        pending.channel = channel
        self.emit(
            "policy.change_applied",
            id=pending.id,
            kind=pending.kind,
            summary=pending.summary,
            version=self.state.version,
            channel=channel,
        )
        self._save()
        return True

    def _decline(self, pending: PendingChange, channel: str) -> None:
        pending.status = "declined"
        pending.decided_at = self.w.now()
        pending.channel = channel
        self.emit("policy.change_declined", id=pending.id, kind=pending.kind)
        self._save()

    def _tell(self, pending: PendingChange, kind: str, text: str) -> None:
        # Its own topic, not message.to_user, so metrics count only the agent's messages.
        # `id` lets a page match the confirmation to the approval it is waiting on.
        self.emit("policy.confirmation", id=pending.id, kind=kind, text=text)

    def _find(self, change_id: str) -> PendingChange:
        for p in self.state.pending:
            if p.id == change_id:
                return p
        raise ServiceError("not_found", f"no proposed change {change_id!r}")

    def _save(self) -> None:
        if self.store is not None:
            self.store.put(self.name, self.dump_state())
