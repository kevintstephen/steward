"""Rules-only monitor: runs the registered rules (monitor/rules/) with no model call.

In "feeds" mode a rule is re-checked whenever an event matches one of its topics, and every
rule on every tick; in "polling" mode only on ticks. RQ3 compares the two. A finding raises a
trigger when it first appears; once a rule stops reporting it (the problem was fixed), it can
be raised again if it comes back. A rule that fails is reported as a `monitor.error` once per
distinct failure and skipped, so the other rules keep running.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from steward.monitor.base import Trigger, report_error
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
        self.world = world
        self.tracer = tracer
        self.mode = mode
        self._active: dict[str, set[tuple[Any, ...]]] = {r.name: set() for r in self.rules}
        self._failures: set[tuple[str, str, str]] = set()

    def on_event(self, event: Event) -> list[Trigger]:
        if self.mode != "feeds":
            return []
        return self._run([r for r in self.rules if event.topic.startswith(r.topics)], event)

    def on_tick(self, now: datetime) -> list[Trigger]:
        return self._run(self.rules, None)

    def _run(self, rules: list[Rule], event: Event | None) -> list[Trigger]:
        triggers = []
        for rule in rules:
            try:
                findings = rule.check()
            except Exception as e:  # noqa: BLE001 - one broken rule must not silence the others
                failure = (rule.name, type(e).__name__, str(e))
                if failure not in self._failures:
                    self._failures.add(failure)
                    report_error(self.world, self.tracer, f"rule {rule.name}", e)
                continue
            current: set[tuple[Any, ...]] = set()
            for finding in findings:
                if finding.key not in self._active[rule.name] and finding.key not in current:
                    triggers.append(
                        Trigger(
                            rule=rule.name, event=event, action=finding.action, text=finding.text
                        )
                    )
                current.add(finding.key)
            self._active[rule.name] = current
        return triggers
