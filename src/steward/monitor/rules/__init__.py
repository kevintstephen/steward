"""Monitor rules: one small class per kind of problem, found automatically.

To add a rule, add a module to this package with a `Rule` subclass decorated with `@register`.
Set `name` (the trigger's rule name) and `topics` (event topic prefixes that can change its
answer; in feeds mode the rule is re-checked only on those), and implement `check()`, which
returns every problem it sees right now. The monitor raises each finding once, keyed by
`(name, *finding.key)`, so `check()` may report the same problem every time it runs.
"""

from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass
from typing import Any, ClassVar

from steward.monitor.base import Action
from steward.sandbox.world import Service, World


@dataclass(frozen=True)
class Finding:
    key: tuple[Any, ...]  # identifies the problem; a changed problem must get a new key
    text: str  # what is wrong and why it matters, written for the agent
    action: Action = "ask"


class Rule:
    name: ClassVar[str]
    topics: ClassVar[tuple[str, ...]] = ()

    def __init__(self, world: World, memory: dict[str, Any]) -> None:
        self.world = world
        self.memory = memory

    def check(self) -> list[Finding]:
        raise NotImplementedError

    def offering(self, method: str) -> list[Service]:
        """Services that have `method`, e.g. every store with `list_orders`."""
        return [s for s in self.world.services.values() if callable(getattr(s, method, None))]


RULES: dict[str, type[Rule]] = {}


def register(cls: type[Rule]) -> type[Rule]:
    if RULES.get(cls.name, cls) is not cls:
        raise ValueError(f"two monitor rules are named {cls.name!r}")
    RULES[cls.name] = cls
    return cls


def load_rules() -> dict[str, type[Rule]]:
    """Import every module in this package so its rules register; returns them by name."""
    for module in pkgutil.iter_modules(__path__):
        importlib.import_module(f"{__name__}.{module.name}")
    return dict(RULES)
