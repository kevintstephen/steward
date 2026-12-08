"""Prompt variants: a named, hashed change to the single agent's system prompt, for experiments.

A variant is a YAML file in `steward/eval/variants/` (or anywhere, by path) with a `name`, a
`description`, a one-sentence `hypothesis` (the failure it targets and the predicted effect), a
`system_addendum` appended to the default system prompt after a blank line, and optionally an
`effort` and a `max_steps`. The experiment runner records the name and the sha256 of the file's
bytes in `config.json`, so a resumed run refuses an edited variant. A variant applies to the
single ReAct agent on every task it runs. Variants are built here, in the eval package, so the
agent's own default prompt stays untouched until a variant is accepted.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, field_validator

from steward.agent.model import Model
from steward.agent.react import SYSTEM_PROMPT, ReActAgent
from steward.eval.runner import Agent, AgentFactory
from steward.sandbox.world import World
from steward.tasks.spec import TaskSpec
from steward.tools import Toolbox
from steward.tracing import Tracer

VARIANTS_DIR = Path(__file__).parent / "variants"


class Variant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str
    hypothesis: str
    system_addendum: str
    effort: str | None = None
    max_steps: int | None = None
    sha256: str = ""  # of the file's bytes; set by `load_variant`

    @field_validator("name", "hypothesis", "system_addendum")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v

    @field_validator("max_steps")
    @classmethod
    def _positive(cls, v: int | None) -> int | None:
        if v is not None and v < 1:
            raise ValueError("must be at least 1")
        return v

    def system(self, base: str = SYSTEM_PROMPT) -> str:
        """`base` with the addendum after a blank line."""
        return f"{base}\n\n{self.system_addendum.strip()}"

    def config(self) -> dict[str, str]:
        """What `config.json` records: enough to refuse resuming with a changed file."""
        return {"name": self.name, "sha256": self.sha256}


def variant_path(name_or_path: str | Path) -> Path:
    """A variant's file: an existing path as given, else `VARIANTS_DIR/<name>.yaml`."""
    path = Path(name_or_path)
    if path.suffix in (".yaml", ".yml") or path.exists():
        return path
    return VARIANTS_DIR / f"{name_or_path}.yaml"


def load_variant(name_or_path: str | Path) -> Variant:
    """Load and validate a variant; raises OSError, TypeError or ValueError with the reason."""
    path = variant_path(name_or_path)
    if not path.is_file():
        known = sorted(p.stem for p in VARIANTS_DIR.glob("*.yaml"))
        raise FileNotFoundError(f"no variant {name_or_path!r} ({path}); known: {', '.join(known)}")
    data = path.read_bytes()
    raw = yaml.safe_load(data.decode("utf-8"))
    if not isinstance(raw, dict):
        raise TypeError(f"{path}: a variant is a mapping of fields")
    if "sha256" in raw:
        raise ValueError(f"{path}: sha256 is computed from the file, not written in it")
    try:
        variant = Variant.model_validate(raw)
    except ValueError as e:
        raise ValueError(f"{path}: {e}") from e
    return variant.model_copy(update={"sha256": hashlib.sha256(data).hexdigest()})


def variant_agent(model: Model, variant: Variant) -> AgentFactory:
    """A factory for the single ReAct agent on `model` with the variant's prompt and step limit."""
    system = variant.system()

    def make(world: World, toolbox: Toolbox, tracer: Tracer, task: TaskSpec) -> Agent:
        steps = variant.max_steps or task.stopping.max_agent_steps
        return ReActAgent(model, toolbox, world, tracer, system=system, max_steps=steps)

    return make
