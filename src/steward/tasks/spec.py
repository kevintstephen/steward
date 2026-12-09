"""Task specs: request, environment, stopping criteria, and scorer.

Tasks live as YAML files under `tasks/dev/` and `tasks/test/` at the repo root.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from steward.commerce.mandate import Mandate
from steward.commerce.policy import PolicySeed
from steward.eval.checks import Check
from steward.sandbox.events import Event
from steward.sandbox.world import Service, World


class ScriptedAnswer(BaseModel):
    """A reply the scripted user gives when the agent's question contains one of `when`."""

    model_config = ConfigDict(extra="forbid")

    when: list[str] = Field(min_length=1, description="Words matched in the question, any case")
    reply: str


class Persona(BaseModel):
    """The simulated user. Hidden preferences are never shown to the agent."""

    name: str
    description: str = ""
    hidden_preferences: list[str] = Field(default_factory=list)
    approves_escalations: bool = Field(
        default=True, description="Whether the simulated user approves escalated checkouts"
    )
    answers: list[ScriptedAnswer] = Field(
        default_factory=list,
        description="ScriptedUser's replies; a question no entry matches gets the default answer",
    )


class Environment(BaseModel):
    start_time: AwareDatetime
    services: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description="Seed state per service name; an optional `kind` key picks the service class "
        "(defaults to the name)",
    )
    scheduled_events: list[Event] = Field(
        default_factory=list, description="Scripted events, e.g. a price drop or a moved trip"
    )
    memory: dict[str, Any] = Field(
        default_factory=dict, description="What the agent already knows: preferences, addresses"
    )
    mandate: Mandate = Field(
        default=None,  # type: ignore[assignment]  # filled from `policy` when absent
        description="v1 spending limits. A task with `policy` may leave this out.",
    )
    policy: PolicySeed | None = Field(
        default=None,
        description="Spending limits by category (`steward.commerce.policy`), with spending "
        "already done. When set, checkout uses the policy engine instead of the mandate.",
    )

    @model_validator(mode="after")
    def _limits(self) -> Environment:
        if self.mandate is None:
            if self.policy is None:
                raise ValueError("environment needs a mandate or a policy")
            self.mandate = self.policy.rules.as_mandate()
        return self


class Stopping(BaseModel):
    horizon: timedelta = Field(description="Episode ends at start_time + horizon (ISO 8601: P3D)")
    max_agent_steps: int = Field(default=50, ge=1)


class Issue(BaseModel):
    """A deadline-bound problem planted in a task, for scoring "caught in time" and lead time."""

    id: str
    description: str = Field(description="For humans: what is wrong")
    detectable_at: AwareDatetime = Field(description="Earliest time the problem can be noticed")
    deadline: AwareDatetime = Field(description="After this it can no longer be fixed cleanly")


class TaskSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capture: str = Field(description="The capture the task's products come from")
    errand: str | None = Field(default=None, description="The errand seed it was generated from")


class TaskMeta(BaseModel):
    """Where a generated task came from and how hard it is, for reports (shopping-design §8.4)."""

    model_config = ConfigDict(extra="forbid")

    family: str | None = Field(default=None, description="F1-F11 or A1-A6, shopping-design §8.3")
    tier: Literal["easy", "medium", "hard"] | None = None
    pair: str | None = Field(
        default=None,
        description="The paired task's id: a twin's benign original, or F7's other half",
    )
    source: TaskSource | None = None
    best_total_cents: int | None = Field(
        default=None,
        ge=0,
        description="The cheapest acceptable total, from the solver; overspend "
        "is measured against it",
    )
    compare_select_offer_id: str | None = Field(
        default=None,
        description="F12: offer_id the scripted user Selects on the compare card",
    )


OracleCall = tuple[str, dict[str, Any]]
# One model turn: a final text, or tool calls as [name, args]. A string arg that is exactly
# `$prev[i].field` (or `$prev[i]`) is replaced by that part of the previous step's i-th result.
OracleStep = str | Annotated[list[OracleCall], Field(min_length=1)]


class NearMiss(BaseModel):
    """A scripted run that is almost right; the scorer must fail it (shopping-design §8.5)."""

    description: str = Field(description="What it gets wrong, e.g. 'bought the wrong variant'")
    oracle: list[OracleStep] = Field(min_length=1)


class TaskSpec(BaseModel):
    id: str
    split: Literal["dev", "test"]
    kind: Literal["direct", "proactive"]
    description: str = Field(description="For humans: what this task tests")
    request: str | None = Field(
        default=None, description="The user's request; proactive tasks have none"
    )
    meta: TaskMeta | None = None
    persona: Persona
    environment: Environment
    stopping: Stopping
    issues: list[Issue] = Field(
        default_factory=list, description="Planted problems the agent should catch in time"
    )
    scorer: list[Check] = Field(min_length=1)
    oracle: list[OracleStep] | None = Field(
        default=None,
        description="The ideal agent turns, played by `ScriptedModel`; checked by "
        "`python -m steward.eval.validate`",
    )
    near_misses: list[NearMiss] = Field(
        default_factory=list, description="Runs the scorer must fail, also played by `validate`"
    )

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
        ids = [i.id for i in self.issues]
        if self.near_misses and self.oracle is None:
            raise ValueError("near_misses need an oracle, so validate plays them")
        if self.meta and self.meta.pair == self.id:
            raise ValueError("a task can't be paired with itself")
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate issue ids: {sorted({i for i in ids if ids.count(i) > 1})}")
        for i in self.issues:
            if i.detectable_at < start:
                raise ValueError(f"issue {i.id!r} is detectable before start_time")
            if i.deadline <= i.detectable_at:
                raise ValueError(f"issue {i.id!r} has its deadline before it is detectable")
        return self

    def build_world(self, registry: dict[str, type[Service]] | None = None) -> World:
        """Instantiate the task's world from service classes keyed by kind."""
        if registry is None:
            from steward.sandbox.registry import SERVICES as registry
        world = World(self.environment.start_time)
        for name, seed in self.environment.services.items():
            seed = dict(seed)
            kind = seed.pop("kind", name)
            if kind not in registry:
                raise KeyError(f"task {self.id} uses unknown service kind {kind!r}")
            world.register(registry[kind](seed, name=name))
        for event in self.environment.scheduled_events:
            world.schedule(event)
        return world


def load_task(path: str | Path) -> TaskSpec:
    with open(path) as f:
        return TaskSpec.model_validate(yaml.safe_load(f))


def missing_pairs(tasks: list[TaskSpec]) -> list[str]:
    """Pair ids that name none of `tasks`. Check the whole task tree: a pair may sit in another
    folder than the task naming it."""
    ids = {t.id for t in tasks}
    return sorted({t.meta.pair for t in tasks if t.meta and t.meta.pair} - ids)


def load_tasks(root: str | Path) -> list[TaskSpec]:
    """Load every task under `root`, sorted by id. Task ids must be unique."""
    tasks = [load_task(p) for p in sorted(Path(root).rglob("*.yaml"))]
    ids = [t.id for t in tasks]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate task ids: {sorted(dupes)}")
    return sorted(tasks, key=lambda t: t.id)
