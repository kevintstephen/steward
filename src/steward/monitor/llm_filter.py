"""LLM filter: a monitor that wraps another (normally `RulesMonitor`) and lets a model pick the action.

Every trigger the inner monitor raises goes to the model, which answers through a `decide`
tool with ignore, notify, ask or act and a reason: one model call per trigger, none when the
inner monitor is quiet. The trigger's rule, event and text pass through unchanged. If the model
fails or doesn't call the tool properly, the failure is reported as a `monitor.error` and the
rule's own action stands, so a broken filter degrades to rules-only instead of losing alerts.
This is RQ3's `rules+llm` mode.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from contextlib import nullcontext
from datetime import datetime
from typing import TYPE_CHECKING, Any, get_args

from pydantic_core import to_jsonable_python

from steward.monitor.base import Action, Monitor, Trigger, report_error
from steward.monitor.rules_monitor import Mode, RulesMonitor
from steward.sandbox.events import Event
from steward.sandbox.world import World
from steward.tracing import Tracer

if TYPE_CHECKING:
    from steward.agent.model import Model

ACTIONS: tuple[str, ...] = get_args(Action)
_MEMORY_KEYS = ("preferences", "addresses", "orders")

FILTER_PROMPT = """\
You screen alerts for a personal assistant that handles its user's errands: travel, \
shopping and bookings. A rule has spotted something that may need attention. Decide how the \
assistant should handle it by calling the `decide` tool once.

- ignore: not a real problem, or too small to be worth anyone's attention. The assistant is not woken.
- notify: the user should know, but there is nothing to decide. The assistant tells the user.
- ask: fixing it needs the user's decision (it spends money, cancels or changes plans, or \
depends on what the user wants). The assistant asks before acting.
- act: the fix is clearly what the user wants and is within what the assistant may do on its \
own; the assistant fixes it and reports back.

Interrupting the user has a cost: prefer ignore or notify when no decision is needed, and ask \
over act when in doubt. Never pick ignore for a problem that will cost the user money or \
break their plans if nobody acts.

What the assistant knows about the user:
{memory}"""

DECIDE_TOOL: dict[str, Any] = {
    "name": "decide",
    "description": "Choose how the assistant handles this alert.",
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(ACTIONS)},
            "reason": {"type": "string", "description": "One sentence: why this action"},
        },
        "required": ["action", "reason"],
    },
}


class FilterError(Exception):
    """The model answered without a valid `decide` call."""


class LLMFilterMonitor:
    def __init__(
        self,
        inner: Monitor,
        model: Model,
        world: World,
        memory: dict[str, Any],
        tracer: Tracer | None = None,
    ) -> None:
        self.inner = inner
        self.model = model
        self.world = world
        self.tracer = tracer
        self.memory = memory

    @property
    def system(self) -> str:
        """The filter prompt with what memory holds now, so writes during the episode count."""
        # A live memory view is an empty dict that answers `.get`, so read it key by key.
        known = dict(self.memory) or {k: v for k in _MEMORY_KEYS if (v := self.memory.get(k))}
        return FILTER_PROMPT.format(
            memory=json.dumps(to_jsonable_python(known), indent=2) if known else "(nothing)"
        )

    def on_event(self, event: Event) -> list[Trigger]:
        return [self._filter(t) for t in self.inner.on_event(event)]

    def on_tick(self, now: datetime) -> list[Trigger]:
        return [self._filter(t) for t in self.inner.on_tick(now)]

    def _filter(self, trigger: Trigger) -> Trigger:
        attrs = {
            "steward.monitor.rule": trigger.rule,
            "steward.monitor.rule_action": trigger.action,
        }
        with self._span(f"monitor.filter {trigger.rule}", attrs) as span:
            try:
                action, reason = self._decide(trigger)
            except Exception as e:  # noqa: BLE001 - a broken filter must not drop the alert
                report_error(self.world, self.tracer, f"llm filter {trigger.rule}", e)
                return trigger
            if span is not None:
                span.update({"steward.monitor.action": action, "steward.monitor.reason": reason})
        return trigger.model_copy(update={"action": action})

    def _span(self, name: str, attrs: dict[str, Any]) -> Any:
        return self.tracer.span(name, attrs) if self.tracer else nullcontext()

    def _decide(self, trigger: Trigger) -> tuple[Action, str]:
        source = trigger.event.topic if trigger.event else "a scheduled check"
        alert = (
            f"Now: {self.world.now().isoformat()}\n"
            f"Rule: {trigger.rule} (found on {source}; the rule suggests {trigger.action})\n\n"
            f"{trigger.text}"
        )
        attrs = {"gen_ai.operation.name": "chat", "gen_ai.request.model": self.model.name}
        with self._span(f"chat {self.model.name}", attrs) as span:
            turn = self.model.respond(
                self.system, [{"role": "user", "content": alert}], [DECIDE_TOOL]
            )
            if span is not None:
                span.update(
                    {
                        "gen_ai.response.model": turn.model,
                        "gen_ai.response.finish_reasons": [turn.stop_reason],
                        **{f"gen_ai.usage.{k}": v for k, v in turn.usage.items()},
                        "steward.output": to_jsonable_python(turn.content),
                    }
                )
        calls = [c for c in turn.tool_calls if c.name == "decide"]
        if len(calls) != 1:
            raise FilterError(f"expected one decide call, got {len(calls)}: {turn.text[:200]!r}")
        action, reason = calls[0].input.get("action"), calls[0].input.get("reason", "")
        if action not in ACTIONS:
            raise FilterError(f"action {action!r} is not one of {list(ACTIONS)}")
        return action, str(reason)


def llm_filter(
    make_model: Callable[[], Model], mode: Mode = "feeds", rules: Iterable[str] | None = None
) -> Callable[[World, dict[str, Any], Tracer | None], LLMFilterMonitor]:
    """A `monitor_factory` for `run_episode`: `RulesMonitor(mode, rules)` behind the LLM filter."""

    def factory(world: World, memory: dict[str, Any], tracer: Tracer | None) -> LLMFilterMonitor:
        inner = RulesMonitor(world, memory, tracer, mode=mode, rules=rules)
        return LLMFilterMonitor(inner, make_model(), world, memory, tracer)

    return factory
