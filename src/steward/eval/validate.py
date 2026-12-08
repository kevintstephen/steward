"""CLI: check that every task is solvable by playing its `oracle` (no model calls).

    uv run python -m steward.eval.validate tasks/
    uv run python -m steward.eval.validate tasks/dev/proactive/price-drop.yaml --monitor feeds

Each task's oracle is played by `ScriptedModel` through `run_episode`; proactive tasks run with
the rules monitor, in both modes unless `--monitor` picks one. A run fails if any check fails,
an oracle tool call returns an error, a `$prev` reference can't be resolved, or some oracle
steps never ran. A task's `near_misses` are played the same way, and each must fail the scorer.
Tasks without an oracle are listed and skipped. Exits 1 if any run failed.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Literal

from pydantic_core import to_jsonable_python

from steward.agent import ScriptedModel
from steward.eval.runner import Episode, run_episode
from steward.monitor import RulesMonitor
from steward.tasks.spec import OracleStep, TaskSpec, load_task, load_tasks

MODES = ("feeds", "polling")
_REF = re.compile(r"\$prev\[(\d+)\]((?:\.[A-Za-z_]\w*|\[\d+\])*)")
_PART = re.compile(r"\.([A-Za-z_]\w*)|\[(\d+)\]")


class OracleError(Exception):
    """The oracle itself is broken: a `$prev` reference that does not resolve."""


@dataclass
class Oracle:
    """A task's oracle as a `ScriptedModel`, remembering which steps have run."""

    steps: list[OracleStep]
    ran: set[int] = field(default_factory=set)

    def model(self) -> ScriptedModel:
        return ScriptedModel([self._play(i, s) for i, s in enumerate(self.steps)])

    def _play(self, i: int, step: OracleStep) -> Callable[[list[Any]], Any]:
        def play(prev: list[Any]) -> Any:
            self.ran.add(i)
            if isinstance(step, str):
                return step
            try:
                # YAML dates become strings, as a model would send them.
                return [(name, _resolve(to_jsonable_python(args), prev)) for name, args in step]
            except OracleError as e:
                raise OracleError(f"oracle step {i + 1}: {e}") from None

        return play


def _resolve(value: Any, prev: list[Any]) -> Any:
    if isinstance(value, dict):
        return {k: _resolve(v, prev) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, prev) for v in value]
    if not isinstance(value, str) or not value.startswith("$prev"):
        return value
    m = _REF.fullmatch(value)
    if m is None:
        raise OracleError(f"{value!r} is not a reference like $prev[0].id")
    index = int(m[1])
    if index >= len(prev):
        raise OracleError(f"{value}: the previous step returned {len(prev)} result(s)")
    out = prev[index]
    for name, pos in _PART.findall(m[2]):
        try:
            out = out[name] if name else out[int(pos)]
        except (KeyError, IndexError, TypeError):
            raise OracleError(f"{value}: no {name or f'[{pos}]'!r} in {out!r}") from None
    return out


@dataclass
class Result:
    task: TaskSpec
    mode: str | None  # the monitor mode for a proactive task
    status: Literal["PASS", "FAIL", "SKIP", "ERROR"]
    problems: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        where = f"{self.task.id} ({self.mode})" if self.mode else self.task.id
        if self.status == "SKIP":
            return f"SKIP  {where}: {'; '.join(self.problems)}"
        lines = [f"{self.status:<5} {where}"]
        lines += [f"      x {p}" for p in self.problems]
        return "\n".join(lines)


def validate(task: TaskSpec, mode: str | None = None) -> Result:
    """Play `task`'s oracle once; `mode` is the monitor mode, used for proactive tasks only."""
    mode = (mode or MODES[0]) if task.kind == "proactive" else None
    if task.oracle is None:
        return Result(task, None, "SKIP", ["no oracle"])
    oracle = Oracle(task.oracle)
    monitor = partial(RulesMonitor, mode=mode) if mode else None
    try:
        ep = run_episode(task, oracle.model(), monitor_factory=monitor)
    except OracleError as e:
        return Result(task, mode, "ERROR", [str(e)])
    except Exception as e:  # noqa: BLE001 - one broken task must not stop the others
        return Result(task, mode, "ERROR", [f"{type(e).__name__}: {e}"])
    problems = _tool_errors(ep)
    unused = [i + 1 for i in range(len(task.oracle)) if i not in oracle.ran]
    if unused:
        problems.append(
            f"oracle steps {unused} never ran (the agent ran {len(ep.runs)} time(s); "
            f"monitor triggers: {[t.rule for t in ep.triggers]})"
        )
    problems += [f"{c.check}: {c.detail}" for c in ep.grade.checks if not c.passed]
    problems += _near_misses_that_pass(task, monitor)
    return Result(task, mode, "FAIL" if problems else "PASS", problems)


def _near_misses_that_pass(task: TaskSpec, monitor: Any) -> list[str]:
    """Play each near miss; every one must fail the scorer, having run all its steps. Tool errors
    in them are fine: an error can be the mistake."""
    problems = []
    for n, miss in enumerate(task.near_misses, 1):
        played = Oracle(miss.oracle)
        try:
            ep = run_episode(task, played.model(), monitor_factory=monitor)
        except Exception as e:  # noqa: BLE001 - a broken near miss must not stop the run
            problems.append(f"near miss {n} ({miss.description}): {type(e).__name__}: {e}")
            continue
        if ep.grade.passed:
            problems.append(f"near miss {n} ({miss.description}) passed the scorer")
        unused = [i + 1 for i in range(len(miss.oracle)) if i not in played.ran]
        if unused:
            problems.append(f"near miss {n} ({miss.description}): steps {unused} never ran")
    return problems


def _tool_errors(ep: Episode) -> list[str]:
    errors = []
    for run in ep.runs:
        names: dict[str, str] = {}
        for message in run.messages:
            if not isinstance(message["content"], list):
                continue
            for block in message["content"]:
                if block.get("type") == "tool_use":
                    names[block["id"]] = block["name"]
                elif block.get("type") == "tool_result" and block.get("is_error"):
                    name = names.get(block["tool_use_id"], "?")
                    errors.append(f"oracle call {name} returned an error: {block['content']}")
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", type=Path, help="Task YAML files or directories")
    parser.add_argument(
        "--monitor", choices=[*MODES, "both"], default="both", help="For proactive tasks"
    )
    args = parser.parse_args(argv)

    tasks = [t for p in args.paths for t in (load_tasks(p) if p.is_dir() else [load_task(p)])]
    modes = MODES if args.monitor == "both" else (args.monitor,)
    results = []
    for task in tasks:
        for mode in modes if task.kind == "proactive" and task.oracle else (None,):
            results.append(validate(task, mode))
            print(results[-1])
    bad = [r for r in results if r.status in ("FAIL", "ERROR")]
    ran = [r for r in results if r.status != "SKIP"]
    print(
        f"\n{len(ran) - len(bad)}/{len(ran)} oracle runs passed; {len(results) - len(ran)} skipped."
    )
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
