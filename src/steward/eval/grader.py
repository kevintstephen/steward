"""Grade an episode: run every check in the task's scorer against the final snapshot."""

from __future__ import annotations

from pydantic import BaseModel

from steward.eval.checks import CheckResult
from steward.sandbox.world import WorldSnapshot
from steward.tasks.spec import TaskSpec


class GradeResult(BaseModel):
    task_id: str
    passed: bool
    checks: list[CheckResult]


def grade(task: TaskSpec, snap: WorldSnapshot) -> GradeResult:
    results = [check.evaluate(snap) for check in task.scorer]
    return GradeResult(task_id=task.id, passed=all(r.passed for r in results), checks=results)
