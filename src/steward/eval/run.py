"""CLI: run tasks with Claude and write traces.

    uv run steward-run tasks/dev/hotel-nyc-usual.yaml
    uv run steward-run tasks/dev --effort high
    uv run steward-run tasks/dev/hotel-nyc-usual.yaml --agent lead
    uv run steward-run tasks/dev/proactive --monitor polling
    uv run steward-run tasks/dev/proactive/wrong-address.yaml --answer "Yes, send it there."
    uv run steward-run tasks/dev/hotel-nyc-usual.yaml --user imessage

Writes runs/<timestamp>/<task-id>.trace.jsonl and .episode.json, and prints a pass/fail line
per task. Proactive tasks run with the rules monitor (--monitor feeds by default). The user is
scripted by default: it follows the persona's approvals, gives the replies the persona scripts
(`persona.answers`), and answers every other question with --answer. `--user llm` plays the persona through the same model; `--user imessage` loads
`user_factory(task)` from `steward.live.imessage`, so a real person replies by text.

Needs your own key: OPENROUTER_API_KEY (the CS329Z course key; see `steward.eval.claude`) or
ANTHROPIC_API_KEY, exported or in a gitignored .env passed as `uv run --env-file .env ...`.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from functools import partial
from importlib import import_module
from pathlib import Path

from steward.agent.lead import lead_agent
from steward.agent.model import Model
from steward.eval.claude import MissingKeyError, claude_model, describe
from steward.eval.runner import AgentFactory, Episode, UserFactory, run_episode
from steward.monitor import RulesMonitor
from steward.sandbox.user import ScriptedUser, llm_user
from steward.tasks.spec import TaskSpec, load_task, load_tasks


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


IMESSAGE_MODULE = "steward.live.imessage"


def resolve_user(choice: str, model: Model, answer: str | None = None) -> UserFactory:
    """A user factory for `run_episode`. Raises ValueError if `choice` can't be loaded."""
    if choice == "scripted":

        def factory(task: TaskSpec) -> ScriptedUser:
            pick = task.meta.compare_select_offer_id if task.meta else None
            return ScriptedUser(task.persona, default_answer=answer, select_offer_id=pick)

        return factory
    if choice == "llm":
        return llm_user(lambda: model)
    if choice == "imessage":
        try:
            factory = import_module(IMESSAGE_MODULE).user_factory
        except (ImportError, AttributeError) as e:
            raise ValueError(
                f"--user imessage needs `user_factory(task)` in {IMESSAGE_MODULE} ({e})"
            ) from None
        return factory
    raise ValueError(f"unknown user {choice!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", type=Path, help="Task YAML files or directories")
    parser.add_argument("--model", help="Default: Claude Sonnet 5.5")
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
    parser.add_argument(
        "--user",
        choices=["scripted", "llm", "imessage"],
        default="scripted",
        help="Who answers the agent's questions and approvals",
    )
    parser.add_argument(
        "--answer",
        help="The scripted user's reply to every question (default: 'use your judgment')",
    )
    args = parser.parse_args()
    if args.answer is not None and args.user != "scripted":
        parser.error("--answer is for the scripted user")

    tasks = [t for p in args.paths for t in (load_tasks(p) if p.is_dir() else [load_task(p)])]
    try:
        model = claude_model(args.model, effort=args.effort, fallbacks=not args.no_fallbacks)
    except MissingKeyError as e:
        parser.error(str(e))
    print(describe(model))
    try:
        user = resolve_user(args.user, model, args.answer)
    except ValueError as e:
        parser.error(str(e))
    out = args.out / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)

    passed = 0
    for task in tasks:
        monitor = partial(RulesMonitor, mode=args.monitor) if task.kind == "proactive" else None
        agent = resolve_agent(args.agent, task.kind, model)
        ep = run_episode(task, agent, user_factory=user, monitor_factory=monitor)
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
