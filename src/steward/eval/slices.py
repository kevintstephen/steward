"""Task slices for experiments: the tasks a saved run failed, plus sampled controls.

`only_failed_in` reads saved episodes (`<dir>/<task-id>/r<i>.episode.json`) and keeps the tasks
with at least one failed episode in any of the folders. Controls are tasks that passed every
episode in every folder that ran them, sampled with a fixed seed, so a variant's effect on the
failures can be told apart from damage it does elsewhere. A task list file holds one id per line;
blank lines and `#` comments are skipped.
"""

from __future__ import annotations

import json
import random
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

from steward.tasks.spec import TaskSpec

SLICE_FILE = "slice.json"


@dataclass
class Slice:
    tasks: list[str]  # the chosen ids, in the order the tasks were given
    failed: list[str] = field(default_factory=list)
    controls: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # named by a source but not among the tasks
    sources: list[str] = field(default_factory=list)
    tasks_from: str | None = None
    seed: int | None = None


def _read(path: Path) -> str:
    data = path.read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def outcomes(result_dir: Path) -> dict[str, list[bool]]:
    """Each task's episode outcomes (passed or not) in a saved experiment folder."""
    found: dict[str, list[bool]] = {}
    for path in sorted(Path(result_dir).glob("*/r*.episode.json")):
        raw = json.loads(_read(path))
        found.setdefault(raw["task_id"], []).append(bool(raw["passed"]))
    if not found:
        raise ValueError(f"{result_dir}: no saved episodes")
    return found


def read_task_ids(path: Path) -> list[str]:
    """Task ids from a file, one per line."""
    ids = []
    for line in _read(path).splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            ids.append(line)
    return ids


def select(
    tasks: Sequence[TaskSpec],
    only_failed_in: Sequence[Path] = (),
    controls: int = 0,
    seed: int = 0,
    tasks_from: Path | None = None,
) -> tuple[list[TaskSpec], Slice]:
    """The tasks to run and a description of the choice.

    `tasks_from` narrows `tasks` to the ids in the file. With `only_failed_in`, the result is the
    tasks with a failed episode in any folder, plus `controls` tasks drawn with `seed` from those
    that passed every episode they had.
    """
    if controls and not only_failed_in:
        raise ValueError("--controls needs --only-failed-in")
    if controls < 0:
        raise ValueError("--controls must not be negative")
    by_id = {t.id: t for t in tasks}
    pool = list(by_id)
    missing: list[str] = []
    if tasks_from is not None:
        wanted = read_task_ids(tasks_from)
        missing += [i for i in wanted if i not in by_id]
        keep = set(wanted)
        pool = [i for i in pool if i in keep]
    if not only_failed_in:
        chosen = pool
        info = Slice(tasks=chosen, missing=missing, tasks_from=_str(tasks_from))
        return [by_id[i] for i in chosen], info

    failed: set[str] = set()
    passed: set[str] = set()
    for folder in only_failed_in:
        for task_id, results in outcomes(folder).items():
            if all(results):
                passed.add(task_id)
            else:
                failed.add(task_id)
    passed -= failed  # a task that failed anywhere is no control
    missing += sorted(i for i in failed if i not in by_id)
    failed_ids = [i for i in pool if i in failed]
    candidates = sorted(i for i in pool if i in passed)
    if controls > len(candidates):
        raise ValueError(f"asked for {controls} controls, but only {len(candidates)} tasks passed")
    sampled = set(random.Random(seed).sample(candidates, controls))
    control_ids = [i for i in pool if i in sampled]
    chosen = [i for i in pool if i in failed or i in sampled]
    info = Slice(
        tasks=chosen,
        failed=failed_ids,
        controls=control_ids,
        missing=missing,
        sources=[str(f) for f in only_failed_in],
        tasks_from=_str(tasks_from),
        seed=seed,
    )
    return [by_id[i] for i in chosen], info


def _str(path: Path | None) -> str | None:
    return None if path is None else str(path)


def write(out: Path, info: Slice) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / SLICE_FILE).write_text(json.dumps(asdict(info), indent=2), encoding="utf-8")


def describe(info: Slice) -> str:
    """A few lines for the terminal: what was chosen and why."""
    lines = [f"Slice: {len(info.tasks)} tasks"]
    if info.sources:
        lines.append(f"  failed in {', '.join(info.sources)}: {', '.join(info.failed) or 'none'}")
        lines.append(f"  controls (seed {info.seed}): {', '.join(info.controls) or 'none'}")
    else:
        lines.append(f"  {', '.join(info.tasks)}")
    if info.missing:
        lines.append(f"  not among the given tasks, skipped: {', '.join(info.missing)}")
    return "\n".join(lines)
