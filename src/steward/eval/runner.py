"""Run one task episode end to end: build the world, run the agent, play out the clock, grade."""

from __future__ import annotations

from dataclasses import dataclass

from steward.agent.model import Model
from steward.agent.react import AgentResult, ReActAgent
from steward.commerce.gateway import CommerceGateway
from steward.commerce.mandate import MandateEngine
from steward.commerce.vault import Vault
from steward.eval.grader import GradeResult, grade
from steward.sandbox.user import ScriptedUser, SimulatedUser
from steward.sandbox.world import World, WorldSnapshot
from steward.tasks.spec import TaskSpec
from steward.tools import build_toolbox, describe_environment
from steward.tracing import Tracer


@dataclass
class Episode:
    task: TaskSpec
    agent: AgentResult
    snapshot: WorldSnapshot
    grade: GradeResult
    tracer: Tracer


def opening_message(task: TaskSpec, world: World) -> str:
    return (
        f"{task.request}\n\n"
        f"<context>\n"
        f"Current time: {world.now().isoformat()}\n"
        f"User: {task.persona.name}\n"
        f"Services you can use:\n{describe_environment(world)}\n"
        f"</context>"
    )


def run_episode(task: TaskSpec, model: Model, user: SimulatedUser | None = None) -> Episode:
    if task.kind != "direct":
        raise NotImplementedError("proactive tasks need the monitor, which is not built yet")
    world = task.build_world()
    tracer = Tracer(clock=world.now)
    user = user or ScriptedUser(task.persona)
    gateway = CommerceGateway(
        world, MandateEngine(task.environment.mandate), Vault(), user.approve, tracer
    )
    toolbox = build_toolbox(world, gateway, user, task.environment.memory)
    agent = ReActAgent(model, toolbox, world, tracer, max_steps=task.stopping.max_agent_steps)

    result = agent.run(opening_message(task, world))

    # Play out the rest of the episode so scheduled events (and their consequences) happen.
    end = task.environment.start_time + task.stopping.horizon
    if world.now() < end:
        world.advance_to(end)
    snapshot = world.snapshot()
    return Episode(task, result, snapshot, grade(task, snapshot), tracer)
