"""CLI: run tasks with Claude and write traces.

    uv run steward-run tasks/dev/hotel-nyc-usual.yaml
    uv run steward-run tasks/dev --effort high
    uv run steward-run tasks/dev/hotel-nyc-usual.yaml --agent lead
    uv run steward-run tasks/dev/proactive --monitor polling

Writes runs/<timestamp>/<task-id>.trace.jsonl and .episode.json, and prints a pass/fail line
per task. Proactive tasks run with the rules monitor (--monitor feeds by default). Needs
ANTHROPIC_API_KEY (or another credential the Anthropic SDK can find).
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from functools import partial
from pathlib import Path

from steward.agent.lead import lead_agent
from steward.agent.model import DEFAULT_MODEL, ClaudeModel, Model
from steward.eval.runner import AgentFactory, Episode, run_episode
from steward.monitor import RulesMonitor
from steward.tasks.spec import load_task, load_tasks


def save(ep: Episode, out: Path) -> None:
    ep.tracer.write_jsonl(out / f"{ep.task.id}.trace.jsonl")
    summary = {
        "task_id": ep.task.id,
        "passed": ep.grade.passed,
        "checks": [c.model_dump() for c in ep.grade.checks],
        "runs": [{"stop": r.stop, "steps": r.steps, "final_text": r.final_text} for r in ep.runs],
        "triggers": [t.model_dump(mode="json") for t in ep.triggers],
        "events": [e.model_dump(mode="json") for e in ep.snapshot.log],
    }
    (out / f"{ep.task.id}.episode.json").write_text(json.dumps(summary, indent=2))


def resolve_agent(choice: str, kind: str, model: Model) -> AgentFactory | Model:
    """The lead factory for a direct task. Proactive tasks stay on the single agent.

    The lead does not wake on monitor triggers; a proactive episode keeps the single agent.
    """
    if choice == "lead" and kind == "direct":
        return lead_agent(model)
    return model


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", type=Path, help="Task YAML files or directories")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--no-fallbacks", action="store_true")
    parser.add_argument("--out", type=Path, default=Path("runs"))
    parser.add_argument(
        "--agent",
        choices=["single", "lead"],
        default="single",
        help="Lead delegates to specialists. Proactive tasks always use the single agent.",
    )
    parser.add_argument(
        "--monitor", choices=["feeds", "polling"], default="feeds", help="For proactive tasks"
    )
    args = parser.parse_args()

    tasks = [t for p in args.paths for t in (load_tasks(p) if p.is_dir() else [load_task(p)])]
    out = args.out / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    model = ClaudeModel(args.model, effort=args.effort, fallbacks=not args.no_fallbacks)

    passed = 0
    for task in tasks:
        monitor = partial(RulesMonitor, mode=args.monitor) if task.kind == "proactive" else None
        agent = resolve_agent(args.agent, task.kind, model)
        ep = run_episode(task, agent, monitor_factory=monitor)
        save(ep, out)
        passed += ep.grade.passed
        mark = "PASS" if ep.grade.passed else "FAIL"
        runs = ", ".join(f"{r.stop} in {r.steps} steps" for r in ep.runs) or "agent never ran"
        print(f"{mark} {task.id} ({runs}; {len(ep.triggers)} monitor triggers)")
        for c in ep.grade.checks:
            if not c.passed:
                print(f"     x {c.check}: {c.detail}")
    print(f"\n{passed}/{len(tasks)} passed. Traces in {out}/")


if __name__ == "__main__":
    main()
