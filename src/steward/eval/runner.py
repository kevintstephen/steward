"""Run one task episode end to end: build the world, run the agent, play out the clock, grade.

A direct task starts with the user's request; a proactive task has none, so its agent runs only
when the monitor wakes it. Either way the clock then plays out to the horizon. With a monitor,
the clock moves in one-minute steps: the monitor sees every event as it is published (feeds)
and is polled every hour (ticks), and each notify, ask, or act trigger wakes the agent once,
within a minute, with a self-contained alert. Triggers raised while the agent is running wait
until that run ends. Each run's final reply is published as `agent.reply {text}`, so checks can
grade what the agent told the user in its reply, not only in `message_user`.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Protocol

from steward.agent.model import Model
from steward.agent.react import AgentResult, ReActAgent
from steward.commerce.authority import Prechecker
from steward.commerce.gateway import AuthorityMode, CommerceGateway, make_authority
from steward.commerce.ledger import Ledger
from steward.commerce.mandate import MandateEngine
from steward.commerce.policy_engine import PolicyEngine
from steward.commerce.policy_service import PolicyService
from steward.commerce.vault import Vault
from steward.eval.grader import GradeResult, grade
from steward.monitor import Monitor, Trigger
from steward.monitor.base import report_error
from steward.sandbox.events import Event
from steward.sandbox.services import Memory
from steward.sandbox.user import ScriptedUser, SimulatedUser
from steward.sandbox.world import World, WorldSnapshot
from steward.tasks.spec import TaskSpec
from steward.tools import Toolbox, build_toolbox, describe_environment
from steward.tracing import Tracer

TICK = timedelta(hours=1)  # how often the monitor is polled
STEP = timedelta(minutes=1)  # clock step with a monitor; bounds how late a wake-up can be
MAX_WAKES = 10  # stops an agent whose own actions keep tripping the monitor


class Agent(Protocol):
    def run(self, user_message: str) -> AgentResult: ...


AgentFactory = Callable[[World, Toolbox, Tracer, TaskSpec], Agent]
UserFactory = Callable[[TaskSpec], SimulatedUser]
MonitorFactory = Callable[[World, dict[str, Any], Tracer], Monitor]


def react_agent(model: Model) -> AgentFactory:
    """A factory for the single ReAct agent on `model`, with the task's step limit."""

    def make(world: World, toolbox: Toolbox, tracer: Tracer, task: TaskSpec) -> Agent:
        return ReActAgent(model, toolbox, world, tracer, max_steps=task.stopping.max_agent_steps)

    return make


@dataclass
class Episode:
    task: TaskSpec
    runs: list[AgentResult]  # the request run first (direct tasks), then one per wake-up
    triggers: list[Trigger]  # every trigger the monitor raised, including ignored ones
    snapshot: WorldSnapshot
    grade: GradeResult
    tracer: Tracer

    @property
    def agent(self) -> AgentResult | None:
        """The first run: the request for a direct task, the first wake-up for a proactive one."""
        return self.runs[0] if self.runs else None


def _context(task: TaskSpec, world: World) -> str:
    return (
        f"<context>\n"
        f"Current time: {world.now().isoformat()}\n"
        f"User: {task.persona.name}\n"
        f"Services you can use:\n{describe_environment(world)}\n"
        f"{_limits(world)}"
        f"</context>"
    )


def _limits(world: World) -> str:
    """The spending-limit summary, for tasks with a policy. Empty for v1 mandates."""
    engine = PolicyEngine.on_world(world)
    return "" if engine is None else engine.summary() + "\n"


def opening_message(task: TaskSpec, world: World) -> str:
    return f"{task.request}\n\n{_context(task, world)}"


def wake_message(trigger: Trigger, task: TaskSpec, world: World) -> str:
    return (
        f'<monitor_alert rule="{trigger.rule}" action="{trigger.action}">\n'
        f"{trigger.text}\n"
        f"</monitor_alert>\n\n"
        f"{_context(task, world)}"
    )


class _Watch:
    """Feeds a monitor, records and traces its triggers, and queues the ones that wake the agent."""

    def __init__(self, world: World, tracer: Tracer, monitor: Monitor) -> None:
        self.world = world
        self.tracer = tracer
        self.monitor = monitor
        self.triggers: list[Trigger] = []
        self.queue: deque[Trigger] = deque()
        self._failures: set[tuple[str, str]] = set()
        world.bus.subscribe("*", self._on_event)

    def tick(self) -> None:
        self._safely("tick", lambda: self.monitor.on_tick(self.world.now()))

    def _on_event(self, event: Event) -> None:
        # The monitor's own triggers are published too; feeding them back would loop.
        if not event.topic.startswith("monitor."):
            self._safely(event.topic, lambda: self.monitor.on_event(event))

    def _safely(self, where: str, call: Callable[[], list[Trigger]]) -> None:
        try:
            triggers = call()
        except Exception as e:  # noqa: BLE001 - a broken monitor must not end the episode
            failure = (type(e).__name__, str(e))
            if failure not in self._failures:  # report each distinct failure once
                self._failures.add(failure)
                report_error(self.world, self.tracer, where, e)
            return
        self._record(triggers)

    def _record(self, triggers: list[Trigger]) -> None:
        for t in triggers:
            self.triggers.append(t)
            attrs = {
                "steward.monitor.rule": t.rule,
                "steward.monitor.action": t.action,
                "steward.monitor.event": t.event.topic if t.event else "tick",
                "steward.monitor.text": t.text,
            }
            with self.tracer.span(f"monitor.trigger {t.rule}", attrs):
                self.world.emit(
                    "monitor.trigger",
                    "monitor",
                    rule=t.rule,
                    event=t.event.topic if t.event else None,
                    action=t.action,
                    text=t.text,
                )
            if t.action != "ignore":
                self.queue.append(t)


def spending_engine(task: TaskSpec, world: World) -> MandateEngine | PolicyEngine:
    """The task's spending limits: the policy engine when it has a `policy`, else its mandate.

    For a policy, the ledger is seeded with the task's spending history and the policy
    service is registered, so both show in the snapshot.
    """
    seed = task.environment.policy
    if seed is None:
        return MandateEngine(task.environment.mandate)
    world.register(Ledger({"records": [r.model_dump(mode="json") for r in seed.history]}))
    service = PolicyService({"policy": seed.rules.model_dump(mode="json")})
    world.register(service)
    return PolicyEngine(service)


def _ensure_memory(world: World, seed: dict[str, Any]) -> Memory:
    """Register the task's memory, unless the world already has a memory service."""
    existing = world.services.get("memory")
    if isinstance(existing, Memory):
        return existing
    if existing is not None:
        raise ValueError("service 'memory' is not a Memory service")
    memory = Memory(seed)
    world.register(memory)
    return memory


def _user(task: TaskSpec, user: UserFactory | SimulatedUser | None) -> SimulatedUser:
    if user is None:
        return ScriptedUser(task.persona)
    # A class is a factory even though it has an `approve` method; an instance is a user.
    if isinstance(user, type) or not hasattr(user, "approve"):
        return user(task)  # type: ignore[operator,call-arg]
    return user  # type: ignore[return-value]


def _reply(world: World, result: AgentResult) -> AgentResult:
    if result.final_text:
        world.emit("agent.reply", "agent", text=result.final_text)
    return result


def run_episode(
    task: TaskSpec,
    agent_factory: AgentFactory | Model,
    user_factory: UserFactory | SimulatedUser | None = None,
    monitor_factory: MonitorFactory | None = None,
    *,
    authority: AuthorityMode | None = None,
    prechecker: Prechecker | None = None,
) -> Episode:
    """Run `task` once and grade it. A `Model` or a `SimulatedUser` may be passed directly.

    Checkout uses fixed rules unless `authority` names another mode. `self_check` and
    `rules_precheck` need `prechecker`.
    """
    world = task.build_world()
    memory = _ensure_memory(world, task.environment.memory)
    tracer = Tracer(clock=world.now)
    user = _user(task, user_factory)
    engine = spending_engine(task, world)
    gateway = CommerceGateway(
        world,
        engine,
        Vault(),
        user.approve,
        tracer,
        authority=None if authority is None else make_authority(authority, engine, prechecker),
    )
    toolbox = build_toolbox(world, gateway, user)
    is_model = not isinstance(agent_factory, type) and hasattr(agent_factory, "respond")
    make_agent = react_agent(agent_factory) if is_model else agent_factory  # type: ignore[arg-type]
    agent = make_agent(world, toolbox, tracer, task)  # type: ignore[operator]
    watch = None
    if monitor_factory is not None:
        watch = _Watch(world, tracer, monitor_factory(world, memory.view(), tracer))

    runs: list[AgentResult] = []
    if task.kind == "direct":
        runs.append(_reply(world, agent.run(opening_message(task, world))))

    # Play out the episode so scheduled events (and their consequences) happen.
    end = task.environment.start_time + task.stopping.horizon
    if watch is None:
        if world.now() < end:
            world.advance_to(end)
    else:
        next_tick, wakes = world.now(), 0
        while True:
            if world.now() >= next_tick:
                watch.tick()
                next_tick = world.now() + TICK
            while watch.queue:
                trigger = watch.queue.popleft()
                if wakes < MAX_WAKES:
                    wakes += 1
                    runs.append(_reply(world, agent.run(wake_message(trigger, task, world))))
            if world.now() >= end:
                break
            world.advance_to(min(world.now() + STEP, end))

    snapshot = world.snapshot()
    return Episode(
        task, runs, watch.triggers if watch else [], snapshot, grade(task, snapshot), tracer
    )
