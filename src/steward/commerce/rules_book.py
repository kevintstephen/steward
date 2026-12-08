"""The user's own spending rules and spending, saved outside any task.

A `RulesBook` is what a rules page shows and edits: the current rules, what's spent and left
in each category, proposals from the agent that are waiting for the user, and every past
version. Edits made through it are the user's own (`PolicyService.apply_direct`, channel
`settings`), so they apply at once, large raises included. The agent never calls this.

A task can run on the book's rules instead of its own: `seed()` hands the run a copy, and
`absorb()` brings back what the user decided during the run (rule changes they confirmed in
the chat, proposals still waiting) and any purchases. Runs never write to the book directly,
so the page can be edited while a run is going.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

from steward.commerce.ledger import Ledger, SpendRecord
from steward.commerce.policy import (
    KNOWN_CATEGORIES,
    CategoryRule,
    Policy,
    PolicySeed,
)
from steward.commerce.policy_engine import PolicyEngine
from steward.commerce.policy_service import PolicyService
from steward.commerce.store import StateStore
from steward.sandbox.world import World

# What a new user starts with, to edit into their own. Kept modest on purpose.
STARTER_RULES = Policy(
    approval_threshold_cents=5_000,
    monthly_total_cents=200_000,
    categories={
        "groceries": CategoryRule(budget_cents=60_000, approval_threshold_cents=15_000),
        "household": CategoryRule(budget_cents=20_000),
        "electronics": CategoryRule(budget_cents=30_000, approval_threshold_cents=10_000),
        "clothing": CategoryRule(budget_cents=20_000),
        "food_delivery": CategoryRule(budget_cents=25_000),
        "flights": CategoryRule(approval_threshold_cents=50_000),
        "hotels": CategoryRule(approval_threshold_cents=50_000),
    },
    never_buy={"subscriptions"},
)

RECENT_SPENDING = 30


def local_now() -> datetime:
    return datetime.now().astimezone()


class RulesBook:
    def __init__(
        self,
        store: StateStore,
        starter: Policy | None = None,
        clock: Callable[[], datetime] = local_now,
    ) -> None:
        self.store = store
        self.starter = starter or STARTER_RULES
        self.clock = clock
        self._lock = threading.Lock()
        # Held around a purchase from a chat: read the spending, charge, record it.
        self.purchase_lock = threading.Lock()

    def _open(self) -> tuple[World, PolicyService, Ledger, PolicyEngine]:
        """Fresh services over the store, on today's clock. The first open saves the starter."""
        world = World(self.clock())
        ledger = Ledger(store=self.store)
        service = PolicyService({"policy": self.starter.model_dump(mode="json")}, store=self.store)
        world.register(ledger)
        world.register(service)
        engine = PolicyEngine.on_world(world)
        assert engine is not None
        return world, service, ledger, engine

    # --- What the page shows ----------------------------------------------------------------

    def view(self) -> dict[str, Any]:
        with self._lock:
            world, service, ledger, engine = self._open()
            now = world.now()
            open_changes = service.open_changes()
            records = sorted(ledger.state.records, key=lambda r: r.at, reverse=True)
            return {
                "as_of": now.isoformat(),
                "version": service.state.version,
                "policy": service.policy.model_dump(mode="json"),
                "status": engine.status(),
                "known_categories": KNOWN_CATEGORIES,
                "temporary": [
                    t.model_dump(mode="json") for t in service.policy.temporary if t.until > now
                ],
                "waiting": [
                    {
                        "id": p.id,
                        "at": p.at.isoformat(),
                        "summary": p.summary,
                        "loosening": p.loosening,
                        "large": p.large,
                    }
                    for p in open_changes
                ],
                "history": [
                    {
                        "version": v.version,
                        "at": v.at.isoformat(),
                        "channel": v.channel,
                        "summary": v.summary,
                    }
                    for v in reversed(service.state.versions)
                ],
                "spending": [r.model_dump(mode="json") for r in records[:RECENT_SPENDING]],
                "spending_count": len(records),
            }

    # --- What the user does there -------------------------------------------------------------

    def change(self, change: dict[str, Any]) -> dict[str, Any]:
        """Apply the user's own edit. Raises ValueError or ServiceError for a bad one."""
        with self._lock:
            _, service, _, _ = self._open()
            service.apply_direct(change, "settings")
        return self.view()

    def decide(self, change_id: str, confirm: bool) -> dict[str, Any]:
        """Confirm or decline a change the agent proposed."""
        with self._lock:
            _, service, _, _ = self._open()
            if confirm:
                service.apply_from_settings(change_id)
            else:
                service.decline(change_id)
        return self.view()

    def clear_spending(self) -> dict[str, Any]:
        """Forget sandbox spending. Real purchases stay: they count against real-money caps."""
        with self._lock:
            _, _, ledger, _ = self._open()
            ledger.set_records([r for r in ledger.state.records if r.real])
        return self.view()

    # --- Runs on the book's rules -------------------------------------------------------------

    def seed(self) -> PolicySeed:
        """A copy of the rules and spending for one run."""
        with self._lock:
            _, service, ledger, _ = self._open()
            return PolicySeed(
                rules=service.policy.model_copy(deep=True),
                history=[r.model_copy() for r in ledger.state.records],
            )

    def add_spending(self, records: list[SpendRecord]) -> None:
        """Record purchases now, not at the end of a run (a chat's checkout)."""
        if not records:
            return
        with self._lock:
            _, _, ledger, _ = self._open()
            ledger.record_charge([r.model_copy() for r in records])

    def update_saved(
        self, name: str, change: Callable[[dict[str, Any] | None], dict[str, Any]]
    ) -> None:
        """Read one saved document, change it and save it as one step, so two chats saving
        at once can't undo each other (a chat's memory)."""
        with self._lock:
            self.store.put(name, change(self.store.get(name)))

    def absorb(self, run_world: World, seed: PolicySeed) -> dict[str, int]:
        """Bring back what happened in a run that used `seed`: new purchases and refunds, rule
        changes the user confirmed in the chat, and proposals still waiting. Exceptions and
        recategorizing were for that run's purchases, so they stay with the run."""
        run_service = next(
            (s for s in run_world.services.values() if isinstance(s, PolicyService)), None
        )
        run_ledger = next((s for s in run_world.services.values() if isinstance(s, Ledger)), None)
        if run_service is None or run_ledger is None:
            return {"purchases": 0, "changes": 0, "waiting": 0}
        new_records = run_ledger.state.records[len(seed.history) :]
        changes = waiting = 0
        with self._lock:
            book_world, service, ledger, _ = self._open()
            if new_records:
                # A task runs on its own sandbox dates, but its purchases are the user's spending
                # now: move them to the book's clock, keeping their spacing, so they land in the
                # current period instead of the task's month.
                shift = book_world.now() - run_world.now()
                ledger.record_charge(
                    [r.model_copy(update={"at": r.at + shift}) for r in new_records]
                )
            for p in run_service.state.pending:
                # Exceptions and recategorizing were for the run's own purchases. An undo in a
                # run undid the run's copy, not these rules, so it isn't carried over.
                if p.kind in ("exception", "recategorize", "undo"):
                    continue
                if p.status == "applied" and p.channel == "user":
                    # Re-checked against the rules now: a change that has become a large raise
                    # since the run started waits for the settings page.
                    if service.replay(p.change, "chat").status == "applied":
                        changes += 1
                    else:
                        waiting += 1
                elif p.status in ("pending", "needs_settings"):
                    service.propose(p.change)
                    waiting += 1
        return {"purchases": len(new_records), "changes": changes, "waiting": waiting}
