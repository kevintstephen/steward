"""Task specs: request, environment, stopping criteria, and scorer.

Tasks live as YAML files under `tasks/dev/` and `tasks/test/` at the repo root.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import AwareDatetime, BaseModel, Field, model_validator

from steward.commerce.mandate import Mandate
from steward.eval.checks import Check
from steward.sandbox.events import Event
from steward.sandbox.world import Service, World


class Persona(BaseModel):
    """The simulated user. Hidden preferences are never shown to the agent."""

    name: str
    description: str = ""
    hidden_preferences: list[str] = Field(default_factory=list)
    approves_escalations: bool = Field(
        default=True, description="Whether the simulated user approves escalated checkouts"
    )


class Environment(BaseModel):
    start_time: AwareDatetime
    services: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="Seed state per service name"
    )
    scheduled_events: list[Event] = Field(
        default_factory=list, description="Scripted events, e.g. a price drop or a moved trip"
    )
    memory: dict[str, Any] = Field(
        default_factory=dict, description="What the agent already knows: preferences, addresses"
    )
    mandate: Mandate


class Stopping(BaseModel):
    horizon: timedelta = Field(description="Episode ends at start_time + horizon (ISO 8601: P3D)")
    max_agent_steps: int = Field(default=50, ge=1)


class TaskSpec(BaseModel):
    id: str
    split: Literal["dev", "test"]
    kind: Literal["direct", "proactive"]
    description: str = Field(description="For humans: what this task tests")
    request: str | None = Field(
        default=None, description="The user's request; proactive tasks have none"
    )
    persona: Persona
    environment: Environment
    stopping: Stopping
    scorer: list[Check] = Field(min_length=1)

    @model_validator(mode="after")
    def _request_matches_kind(self) -> TaskSpec:
        if self.kind == "direct" and not self.request:
            raise ValueError("direct tasks need a request")
        if self.kind == "proactive" and self.request:
            raise ValueError("proactive tasks must not have a request")
        start = self.environment.start_time
        for e in self.environment.scheduled_events:
            if e.at < start:
                raise ValueError(f"scheduled event {e.topic!r} is before start_time")
        return self

    def build_world(self, registry: dict[str, type[Service]]) -> World:
        """Instantiate the task's world from service classes keyed by service name."""
        world = World(self.environment.start_time)
        for name, seed in self.environment.services.items():
            if name not in registry:
                raise KeyError(f"task {self.id} uses unknown service {name!r}")
            world.register(registry[name](seed))
        for event in self.environment.scheduled_events:
            world.schedule(event)
        return world


def load_task(path: str | Path) -> TaskSpec:
    with open(path) as f:
        return TaskSpec.model_validate(yaml.safe_load(f))


def load_tasks(root: str | Path) -> list[TaskSpec]:
    """Load every task under `root`, sorted by id. Task ids must be unique."""
    tasks = [load_task(p) for p in sorted(Path(root).rglob("*.yaml"))]
    ids = [t.id for t in tasks]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate task ids: {sorted(dupes)}")
    return sorted(tasks, key=lambda t: t.id)
