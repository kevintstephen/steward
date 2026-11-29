"""Policy service: the user's spending rules on the world, and the only way to change them.

The agent can only propose. `propose` records a pending change and sends the user a
confirmation; the change applies only when the user confirms through something the agent
doesn't control:

- in the sandbox, the simulated user's `approve` (wired by `user_confirmer`);
- over text, `handle_reply`, plain code that reads the user's reply before the agent does.
  Loosening needs "YES <code>"; tightening also accepts a plain "YES".
- a large increase can't be confirmed by text at all: it waits for `apply_from_settings`,
  the settings page.

Every applied change is a new entry in `versions` (rule changes) or in `exceptions` /
`overrides` (one purchase), and every proposal stays in `pending` with its outcome, so the
history says who changed what, when and how. Events: `policy.change_proposed`,
`policy.change_applied`, `policy.change_declined`, and `message.to_user` (kind `confirm`)
for the confirmation text.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable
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
)
from steward.commerce.store import StateStore
from steward.sandbox.world import Service, ServiceError, World

Status = Literal["pending", "applied", "declined", "needs_settings"]
_CHANGE = TypeAdapter(PolicyChange)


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
    code: str = Field(description="Shown only to the user; never returned to the agent")
    status: Status = "pending"
    decided_at: AwareDatetime | None = None
    channel: str = ""


class GrantedException(BaseModel):
    change_id: str
    merchant: str
    quote_id: str
    granted_at: AwareDatetime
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
_YES_CODE = re.compile(r"YES\s+(\d{4})")


def sandbox_codes(name: str) -> Callable[[int], str]:
    """Repeatable 4-digit codes for the sandbox. A real channel passes `secrets`-based codes."""
    return lambda n: f"{random.Random(f'{name}:{n}').randrange(10_000):04d}"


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
        self.codes = codes or sandbox_codes(self.name)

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

    @property
    def policy(self) -> Policy:
        return self.state.policy

    # --- Proposing and confirming ----------------------------------------------------------

    def propose(
        self, change: PolicyChange | dict, confirm: Confirmer | None = None
    ) -> PendingChange:
        """Record a proposed change and ask the user to confirm it. Changes nothing by itself.

        With `confirm`, the answer comes back at once (the sandbox). Without it, the change
        waits for `handle_reply` or `apply_from_settings`.
        """
        change = _CHANGE.validate_python(change)
        now = self.w.now()
        n = self.state.next_id
        self.state.next_id += 1
        after = self._policy_after(change)
        cmp = compare(self.policy, after, now)
        one_purchase = isinstance(change, (OneTimeException, Recategorize))
        pending = PendingChange(
            id=f"pc-{n}",
            at=now,
            kind=change.kind,
            change=change,
            summary=describe_change(self.policy, change),
            loosening=cmp.loosening or one_purchase,
            large=cmp.large,
            increase_cents=cmp.increase_cents,
            code=self.codes(n),
        )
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
            self.w.emit(
                "message.to_user",
                "policy",
                kind="notify",
                text=f"Steward proposed a change to your spending rules: {pending.summary}. "
                "It's a large increase, so it can only be made on the settings page.",
            )
            self._save()
            return pending
        reply = f"YES {pending.code}" if pending.loosening else "YES"
        self.w.emit(
            "message.to_user",
            "policy",
            kind="confirm",
            text=f"Change your spending rules: {pending.summary}. Reply {reply} to confirm.",
        )
        self._save()
        if confirm is not None:
            if confirm(pending):
                self._apply(pending, "user")
            else:
                self._decline(pending, "user")
        return pending

    def handle_reply(self, text: str, channel: str = "text") -> PendingChange | None:
        """Apply the open change this reply confirms, if any. Run before the agent sees a reply.

        "YES 1234" confirms the open change with that code. A plain "YES" confirms only when
        exactly one change is open and it tightens the rules. Anything else returns None and
        should go to the agent as an ordinary message.
        """
        said = " ".join(text.strip().upper().split())
        open_ = [p for p in self.state.pending if p.status == "pending"]
        if m := _YES_CODE.fullmatch(said):
            hits = [p for p in open_ if p.code == m.group(1)]
        elif said in ("YES", "Y"):
            hits = [p for p in open_ if not p.loosening]
            if len(open_) != 1:
                hits = []
        else:
            hits = []
        if len(hits) != 1:
            return None
        self._apply(hits[0], channel)
        return hits[0]

    def apply_from_settings(self, change_id: str) -> PendingChange:
        """The settings page: the user applies a proposed change there, large or not."""
        pending = self._find(change_id)
        if pending.status not in ("pending", "needs_settings"):
            raise ServiceError("not_open", f"change {change_id} is already {pending.status}")
        self._apply(pending, "settings")
        return pending

    def decline(self, change_id: str) -> PendingChange:
        pending = self._find(change_id)
        if pending.status in ("pending", "needs_settings"):
            self._decline(pending, "user")
        return pending

    # --- What the engine asks -------------------------------------------------------------

    def exception_for(self, merchant: str, quote_id: str) -> GrantedException | None:
        for e in self.state.exceptions:
            if e.merchant == merchant and e.quote_id == quote_id and e.used_at is None:
                return e
        return None

    def use_exception(self, merchant: str, quote_id: str) -> None:
        e = self.exception_for(merchant, quote_id)
        if e is not None:
            e.used_at = self.w.now()
            self._save()

    def override_for(self, merchant: str, ref: str) -> str | None:
        for o in reversed(self.state.overrides):
            if o.merchant == merchant and o.ref == ref:
                return o.category
        return None

    # --- Internals --------------------------------------------------------------------------

    def _policy_after(self, change: PolicyChange) -> Policy:
        if isinstance(change, Undo):
            if len(self.state.versions) < 2:
                return self.policy
            return self.state.versions[-2].policy
        return apply_change(self.policy, change, self.w.now())

    def _apply(self, pending: PendingChange, channel: str) -> None:
        now = self.w.now()
        change = pending.change
        if isinstance(change, OneTimeException):
            self.state.exceptions.append(
                GrantedException(
                    change_id=pending.id,
                    merchant=change.merchant,
                    quote_id=change.quote_id,
                    granted_at=now,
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

    def _decline(self, pending: PendingChange, channel: str) -> None:
        pending.status = "declined"
        pending.decided_at = self.w.now()
        pending.channel = channel
        self.emit("policy.change_declined", id=pending.id, kind=pending.kind)
        self._save()

    def _find(self, change_id: str) -> PendingChange:
        for p in self.state.pending:
            if p.id == change_id:
                return p
        raise ServiceError("not_found", f"no proposed change {change_id!r}")

    def _save(self) -> None:
        if self.store is not None:
            self.store.put(self.name, self.dump_state())
