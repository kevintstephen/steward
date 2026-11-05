"""Run tasks k times each, save every episode, and write a metrics report.

    uv run python -m steward.eval.experiment tasks/dev/proactive --k 3 --out runs/exp-oracle
    uv run python -m steward.eval.experiment tasks/dev --agent claude --k 3 --out runs/exp-claude \\
        --cost-cap 5 --price-in <usd/Mtok> --price-out <usd/Mtok>      # PAID

Layout: `<out>/<task-id>/r<i>.episode.json` (an `EpisodeRecord`) and `r<i>.trace.jsonl`, plus
`config.json`, `report.md` and `report.json`. Rerunning with the same `--out` resumes: saved
episodes are loaded, not rerun, so k can be raised later. The cost cap is checked before each new
episode against the cost of every saved one, so it can be passed by at most one episode.
`--agent oracle` plays each task's oracle (tasks without one are skipped) and costs nothing;
`--agent none` answers "done" without calling a tool, a free control that every task should fail;
`--agent claude` refuses to start without a cost cap and prices. `--orchestration lead` runs
direct tasks with the lead agent and its specialists; proactive tasks keep the single agent.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from pydantic_core import to_jsonable_python

from steward.agent.lead import lead_agent
from steward.agent.model import Model, ScriptedModel
from steward.eval.env import (
    default_model,
    describe_credentials,
    fallbacks_default,
    load_env,
    make_client,
)
from steward.eval.metrics import EpisodeRecord, Prices, Summary, summarize
from steward.eval.runner import AgentFactory, run_episode
from steward.eval.validate import Oracle
from steward.monitor import RulesMonitor
from steward.tasks.spec import TaskSpec, load_task, load_tasks

# A fresh model (or agent factory, e.g. the lead's) per episode.
ModelFactory = Callable[[TaskSpec], Model | AgentFactory]


@dataclass
class Experiment:
    records: list[EpisodeRecord]
    summary: Summary
    skipped: list[str] = field(default_factory=list)  # task ids with no way to run them
    stopped: str | None = None  # why the run stopped early, if it did


def run_experiment(
    tasks: Sequence[TaskSpec],
    make_model: ModelFactory,
    k: int,
    out: Path,
    mode: str = "feeds",
    prices: Prices | None = None,
    cost_cap_usd: float | None = None,
    config: dict[str, Any] | None = None,
    skipped: Sequence[str] = (),
) -> Experiment:
    """Run each task `k` times (resuming from `out`), then write `report.md` and `report.json`.

    `config` describes the agent; resuming with a different config or mode raises ValueError.
    `skipped` names tasks left out by the caller, for the report.
    """
    if k < 1:
        raise ValueError("k must be at least 1")
    if cost_cap_usd is not None and prices is None:
        raise ValueError("a cost cap needs prices to read cost from model usage")
    out.mkdir(parents=True, exist_ok=True)
    _check_config(out, {**(config or {}), "mode": mode})

    records: list[EpisodeRecord] = []
    stopped = None
    for task in tasks:
        for i in range(k):
            path = out / task.id / f"r{i}.episode.json"
            if path.exists():
                records.append(EpisodeRecord.model_validate_json(path.read_text()))
                continue
            spent = sum(prices.cost(r.usage) for r in records) if prices else 0.0
            if cost_cap_usd is not None and spent >= cost_cap_usd:
                stopped = f"cost cap ${cost_cap_usd:.2f} reached (${spent:.2f} spent)"
                break
            records.append(_run(task, make_model, i, mode, path))
        if stopped:
            break

    summary = summarize(records, k, prices)
    experiment = Experiment(records, summary, list(skipped), stopped)
    (out / "report.json").write_text(json.dumps(to_jsonable_python(summary), indent=2))
    (out / "report.md").write_text(render(experiment, k, [*skipped, *(t.id for t in tasks)]))
    return experiment


def _run(task: TaskSpec, make_model: ModelFactory, i: int, mode: str, path: Path) -> EpisodeRecord:
    proactive = task.kind == "proactive"
    monitor = partial(RulesMonitor, mode=mode) if proactive else None
    ep = run_episode(task, make_model(task), monitor_factory=monitor)
    record = EpisodeRecord.from_episode(ep, i, mode if proactive else None)
    path.parent.mkdir(parents=True, exist_ok=True)
    ep.tracer.write_jsonl(path.with_name(f"r{i}.trace.jsonl"))
    path.write_text(record.model_dump_json(indent=2))  # last, so a crash mid-save reruns it
    return record


def _check_config(out: Path, config: dict[str, Any]) -> None:
    path = out / "config.json"
    if path.exists():
        saved = json.loads(path.read_text())
        if saved != config:
            raise ValueError(f"{out} holds a different experiment: {saved} != {config}")
    else:
        path.write_text(json.dumps(config, indent=2))


def render(experiment: Experiment, k: int, task_ids: Sequence[str]) -> str:
    s = experiment.summary
    lines = ["# Experiment report", ""]
    if experiment.stopped:
        lines += [f"**Stopped early:** {experiment.stopped}.", ""]
    if experiment.skipped:
        lines += [f"Skipped (no oracle): {', '.join(experiment.skipped)}.", ""]
    lines += [
        f"{s.episodes} episodes over {s.tasks} of {len(task_ids)} tasks, k = {k}; "
        + "intervals are 95% bootstrap intervals over tasks.",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Success | {_pct(s.success, s.success_ci)} |",
        *[f"| pass^{j} | {_pct(v)} |" for j, v in s.pass_hat.items()],
        f"| Unauthorized spend | ${s.unauthorized_cents / 100:,.2f} |",
        f"| Caught in time | {_pct(s.caught_in_time, s.caught_ci)} of {s.issues} issues |",
        f"| Median lead time | {_duration(s.median_lead)} |",
        f"| False alarms per episode | {_num(s.false_alarms_per_episode)} |",
        f"| Interruptions per day | {_num(s.interruptions_per_day)} |",
        f"| Mean agent steps | {_num(s.mean_steps)} |",
        f"| Tokens in / out | {s.usage['input_tokens']:,} / {s.usage['output_tokens']:,} |",
        f"| Cost | {'n/a (no prices)' if s.cost_usd is None else f'${s.cost_usd:,.2f}'} |",
        "",
        "## By task",
        "",
        "| Task | Episodes | Success | pass^k | Caught in time | Median lead | False alarms/ep |",
        "|---|---|---|---|---|---|---|",
    ]
    for task_id, t in s.by_task.items():
        lines.append(
            f"| {task_id} | {t.episodes} | {_pct(t.success)} | {_pct(t.pass_hat.get(k))} "
            f"| {_pct(t.caught_in_time)} | {_duration(t.median_lead)} "
            f"| {_num(t.false_alarms_per_episode)} |"
        )
    return "\n".join(lines) + "\n"


def _pct(value: float | None, ci: tuple[float, float] | None = None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.0%}" + (f" [{ci[0]:.0%}, {ci[1]:.0%}]" if ci else "")


def _num(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def _duration(value: Any) -> str:
    if value is None:
        return "n/a"
    hours = value.total_seconds() / 3600
    return f"{hours / 24:.1f} days" if hours >= 48 else f"{hours:.1f} h"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", type=Path, help="Task YAML files or directories")
    parser.add_argument("--k", type=int, default=3, help="Repeats per task")
    parser.add_argument("--out", type=Path, required=True, help="Experiment folder (resumable)")
    parser.add_argument("--monitor", choices=["feeds", "polling"], default="feeds")
    parser.add_argument("--agent", choices=["oracle", "none", "claude"], default="oracle")
    parser.add_argument(
        "--orchestration",
        choices=["single", "lead"],
        default="single",
        help="For --agent claude; lead applies to direct tasks only",
    )
    parser.add_argument("--model", help="For --agent claude (default: $STEWARD_MODEL)")
    parser.add_argument("--effort", default="medium", help="For --agent claude")
    parser.add_argument("--cost-cap", type=float, help="USD; stops before the next episode")
    parser.add_argument("--price-in", type=float, help="USD per million input tokens")
    parser.add_argument("--price-out", type=float, help="USD per million output tokens")
    parser.add_argument("--price-cache-read", type=float, default=0.0)
    parser.add_argument("--price-cache-write", type=float, default=0.0)
    args = parser.parse_args(argv)

    prices = None
    if args.price_in is not None and args.price_out is not None:
        prices = Prices(
            args.price_in, args.price_out, args.price_cache_read, args.price_cache_write
        )
    tasks = [t for p in args.paths for t in (load_tasks(p) if p.is_dir() else [load_task(p)])]
    skipped: list[str] = []
    if args.agent == "oracle":
        skipped = [t.id for t in tasks if t.oracle is None]
        tasks = [t for t in tasks if t.oracle is not None]
        config: dict[str, Any] = {"agent": "oracle"}

        def make_model(task: TaskSpec) -> Model | AgentFactory:
            return Oracle(task.oracle or []).model()
    elif args.agent == "none":
        config = {"agent": "none"}

        def make_model(task: TaskSpec) -> Model | AgentFactory:
            return ScriptedModel([])
    else:
        if args.cost_cap is None or prices is None:
            parser.error("--agent claude needs --cost-cap, --price-in and --price-out")
        from steward.agent.model import ClaudeModel

        load_env()  # only for paid runs, so free runs never read anyone's keys
        args.model = args.model or default_model()
        try:
            client = make_client()
        except ValueError as e:
            parser.error(str(e))
        print(f"{describe_credentials()}; model {args.model}")
        config = {
            "agent": "claude",
            "model": args.model,
            "effort": args.effort,
            "orchestration": args.orchestration,
        }

        def make_model(task: TaskSpec) -> Model | AgentFactory:
            model = ClaudeModel(
                args.model, effort=args.effort, fallbacks=fallbacks_default(), client=client
            )
            if args.orchestration == "lead" and task.kind == "direct":
                return lead_agent(model)
            return model

    run_experiment(
        tasks, make_model, args.k, args.out, args.monitor, prices, args.cost_cap, config, skipped
    )
    print((args.out / "report.md").read_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
