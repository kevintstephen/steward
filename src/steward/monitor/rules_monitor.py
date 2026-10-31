"""Rules-only monitor: runs the registered rules (monitor/rules/) with no model call.

In "feeds" mode a rule is re-checked whenever an event matches one of its topics, and every
rule on every tick; in "polling" mode only on ticks. RQ3 compares the two. Each finding is
raised once, as an `ask` (or the rule's chosen action) trigger.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from steward.monitor.base import Trigger
from steward.monitor.rules import Rule, load_rules
from steward.sandbox.events import Event
from steward.sandbox.world import World
from steward.tracing import Tracer

Mode = Literal["feeds", "polling"]


class RulesMonitor:
    def __init__(
        self,
        world: World,
        memory: dict[str, Any],
        tracer: Tracer | None = None,
        mode: Mode = "feeds",
        rules: Iterable[str] | None = None,
    ) -> None:
        """`rules` names the rules to run; all registered rules by default."""
        available = load_rules()
        names = sorted(available) if rules is None else list(rules)
        unknown = [n for n in names if n not in available]
        if unknown:
            raise ValueError(f"unknown monitor rules: {unknown}; known: {sorted(available)}")
        self.rules: list[Rule] = [available[n](world, memory) for n in names]
        self.mode = mode
        self._raised: set[tuple[Any, ...]] = set()

    def on_event(self, event: Event) -> list[Trigger]:
        if self.mode != "feeds":
            return []
        return self._run([r for r in self.rules if event.topic.startswith(r.topics)], event)

    def on_tick(self, now: datetime) -> list[Trigger]:
        return self._run(self.rules, None)

    def _run(self, rules: list[Rule], event: Event | None) -> list[Trigger]:
        triggers = []
        for rule in rules:
            for finding in rule.check():
                key = (rule.name, *finding.key)
                if key in self._raised:
                    continue
                self._raised.add(key)
                triggers.append(
                    Trigger(rule=rule.name, event=event, action=finding.action, text=finding.text)
                )
        return triggers
