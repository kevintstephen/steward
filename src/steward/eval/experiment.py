"""Run tasks k times each, save every episode, and write a metrics report.

    uv run python -m steward.eval.experiment tasks/dev/proactive --k 3 --out runs/exp-oracle
    uv run --env-file .env python -m steward.eval.experiment tasks/dev/shop --agent llm \\
        --model openai/gpt-6.2-sol --k 3 --out runs/exp-gpt --cost-cap 5             # PAID

Layout: `<out>/<task-id>/r<i>.episode.json` (an `EpisodeRecord`) and `r<i>.trace.jsonl`, plus
`config.json`, `report.md` and `report.json`. Rerunning with the same `--out` resumes: saved
episodes are loaded, not rerun, so k can be raised later. The cost cap is checked before each new
episode against the cost of every saved one, so it can be passed by at most one episode.
`--agent oracle` plays each task's oracle (tasks without one are skipped) and costs nothing;
`--agent none` answers "done" without calling a tool, a free control that every task should fail;
`--agent llm` (or its alias `claude`) runs `--model`, any OpenRouter id (default Claude Sonnet
5.5; see `steward.eval.claude.make_model`) or `google-ai/<gemini id>` on Google AI Studio, priced
at the OpenRouter `google/<gemini id>` rates as a proxy unless prices are passed. It refuses to start without a cost cap. Without
`--price-in` and `--price-out` it reads the model's prices from OpenRouter's public model list.
The report's cost is the provider-reported one when every episode's calls all reported it (from
the saved traces), and token usage at those prices otherwise; it says which. Every paid call is
also written to `runs/paid-ledger.jsonl`, and `STEWARD_LIVE_DAILY_USD` stops a run that reaches
the daily cap. `--orchestration lead` runs direct tasks with the lead agent and its specialists;
proactive tasks keep the single agent.

`--variant <name or path>` runs the single agent with a prompt variant (`steward.eval.variant`),
recorded in `config.json`; it works with `--agent llm` and, as a free check, `--agent none`.
`--only-failed-in <dir>` (repeatable) runs only the tasks with a failed episode there, and
`--controls N --seed S` adds N tasks that passed every episode there; `--tasks-from <file>`
keeps the ids listed in a file. A slice prints the chosen ids and writes `slice.json` to `--out`:

    uv run python -m steward.eval.experiment tasks/dev/shop --agent none --variant verify-charge \
        --only-failed-in results/shop-v1/v0-dev/haiku-5-5 --controls 4 --k 1 --out runs/dry
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from pydantic_core import to_jsonable_python

from steward.agent.lead import lead_agent
from steward.agent.model import Model, ScriptedModel
from steward.eval import slices
from steward.eval.budget import BudgetExceeded
from steward.eval.claude import OPENROUTER_MODEL
from steward.eval.metrics import EpisodeRecord, Prices, Summary, summarize
from steward.eval.openai_compat import ModelAPIError
from steward.eval.runner import AgentFactory, run_episode
from steward.eval.validate import Oracle
from steward.eval.variant import Variant, load_variant, variant_agent
from steward.monitor import RulesMonitor
from steward.tasks.spec import TaskSpec, load_task, load_tasks

# A fresh model (or agent factory, e.g. the lead's) per episode.
ModelFactory = Callable[[TaskSpec], Model | AgentFactory]
PROVIDER_COST = "provider-reported"
TOKEN_COST = "token usage at the configured prices"
COST_ATTRIBUTE = "gen_ai.usage.cost_usd"


@dataclass
class Experiment:
    records: list[EpisodeRecord]
    summary: Summary
    skipped: list[str] = field(default_factory=list)  # task ids with no way to run them
    stopped: str | None = None  # why the run stopped early, if it did
    cost_source: str | None = None  # PROVIDER_COST or TOKEN_COST, when there are prices


def _read(path: Path) -> str:
    """A saved file as text. Older runs saved on Windows may be in its code page, not UTF-8."""
    data = path.read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252")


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
    reported: list[float | None] = []  # each record's provider-reported cost, if complete
    stopped = None
    for task in tasks:
        for i in range(k):
            path = out / task.id / f"r{i}.episode.json"
            if not path.exists():
                spent = _spent(records, reported, prices) if prices else 0.0
                if cost_cap_usd is not None and spent >= cost_cap_usd:
                    stopped = f"cost cap ${cost_cap_usd:.2f} reached (${spent:.2f} spent)"
                    break
                try:
                    records.append(_run(task, make_model, i, mode, path))
                except (BudgetExceeded, ModelAPIError) as e:
                    # The episode isn't saved, so a rerun with the same --out starts it again.
                    stopped = f"{task.id} r{i} not finished: {e}"
                    break
            else:
                records.append(EpisodeRecord.model_validate_json(_read(path)))
            if prices:
                reported.append(provider_cost(path.with_name(f"r{i}.trace.jsonl")))
        if stopped:
            break

    summary = summarize(records, k, prices)
    cost_source = None
    if prices:
        cost_source = TOKEN_COST
        if records and all(c is not None for c in reported):
            summary.cost_usd = sum(c for c in reported if c is not None)
            cost_source = PROVIDER_COST
    experiment = Experiment(records, summary, list(skipped), stopped, cost_source)
    report = to_jsonable_python(summary)
    if cost_source:
        report["cost_source"] = cost_source
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out / "report.md").write_text(
        render(experiment, k, [*skipped, *(t.id for t in tasks)]), encoding="utf-8"
    )
    return experiment


def _run(task: TaskSpec, make_model: ModelFactory, i: int, mode: str, path: Path) -> EpisodeRecord:
    proactive = task.kind == "proactive"
    monitor = partial(RulesMonitor, mode=mode) if proactive else None
    ep = run_episode(task, make_model(task), monitor_factory=monitor)
    record = EpisodeRecord.from_episode(ep, i, mode if proactive else None)
    path.parent.mkdir(parents=True, exist_ok=True)
    ep.tracer.write_jsonl(path.with_name(f"r{i}.trace.jsonl"))
    path.write_text(
        record.model_dump_json(indent=2), encoding="utf-8"
    )  # last, so a crash mid-save reruns it
    return record


def provider_cost(trace: Path) -> float | None:
    """The USD the provider reported for an episode's model calls; None unless every call did."""
    if not trace.exists():
        return None
    total = 0.0
    for line in _read(trace).splitlines():
        attributes = json.loads(line).get("attributes", {})
        if attributes.get("gen_ai.operation.name") != "chat":
            continue
        cost = attributes.get(COST_ATTRIBUTE)
        if not isinstance(cost, int | float):
            return None
        total += cost
    return total


def _spent(
    records: Sequence[EpisodeRecord], reported: Sequence[float | None], prices: Prices
) -> float:
    """Spend so far: each episode's provider-reported cost, or its tokens at `prices`."""
    return sum(prices.cost(r.usage) if c is None else c for r, c in zip(records, reported))


def _comparable(saved: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """`saved` as this version would write it, for folders made before `llm` and `prices`.

    Prices don't change what an episode does, only what it costs, so a resume whose prices
    differ (OpenRouter's list moved, or flags were passed) still matches; the report uses
    the current ones.
    """
    saved = dict(saved)
    if saved.get("agent") == "claude":
        saved["agent"] = "llm"
    for later in ("prices", "model_id"):
        if later in config and (later == "prices" or later not in saved):
            saved[later] = config[later]
    return saved


def _check_config(out: Path, config: dict[str, Any]) -> None:
    path = out / "config.json"
    if path.exists():
        saved = json.loads(_read(path))
        if _comparable(saved, config) != config:
            raise ValueError(f"{out} holds a different experiment: {saved} != {config}")
    else:
        path.write_text(json.dumps(config, indent=2), encoding="utf-8")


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
        f"| Mean overspend vs. best total | {_dollars(s.mean_overspend_cents)} |",
        f"| Money lost / recovered | ${s.lost_cents / 100:,.2f} / ${s.recovered_cents / 100:,.2f} |",
        f"| Mean agent steps | {_num(s.mean_steps)} |",
        f"| Tokens in / out | {s.usage['input_tokens']:,} / {s.usage['output_tokens']:,} |",
        f"| Cost | {_cost(s.cost_usd, experiment.cost_source)} |",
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


def _cost(usd: float | None, source: str | None) -> str:
    if usd is None:
        return "n/a (no prices)"
    return f"${usd:,.2f}" + (f" ({source})" if source else "")


def _dollars(cents: float | None) -> str:
    return "n/a" if cents is None else f"${cents / 100:,.2f}"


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
    parser.add_argument(
        "--agent",
        choices=["oracle", "none", "llm", "claude"],
        default="oracle",
        help="llm runs --model (PAID); claude is the same thing under its old name",
    )
    parser.add_argument(
        "--orchestration",
        choices=["single", "lead"],
        default="single",
        help="For --agent llm; lead applies to direct tasks only",
    )
    parser.add_argument(
        "--model",
        help=f"For --agent llm: any OpenRouter id (default {OPENROUTER_MODEL}), or google-ai/<id>",
    )
    parser.add_argument(
        "--effort", help="For --agent llm: reasoning effort (default the variant's, else medium)"
    )
    parser.add_argument("--cost-cap", type=float, help="USD; stops before the next episode")
    parser.add_argument("--price-in", type=float, help="USD per million input tokens")
    parser.add_argument("--price-out", type=float, help="USD per million output tokens")
    parser.add_argument("--price-cache-read", type=float, default=0.0)
    parser.add_argument("--price-cache-write", type=float, default=0.0)
    parser.add_argument(
        "--variant", help="Prompt variant: a name in steward/eval/variants/ or a YAML path"
    )
    parser.add_argument(
        "--only-failed-in",
        type=Path,
        action="append",
        default=[],
        metavar="DIR",
        help="Run only tasks with a failed episode in this saved experiment (repeatable)",
    )
    parser.add_argument(
        "--controls", type=int, default=0, help="With --only-failed-in: add N always-passed tasks"
    )
    parser.add_argument("--seed", type=int, default=0, help="Seed for sampling --controls")
    parser.add_argument("--tasks-from", type=Path, help="Keep only the task ids in this file")
    args = parser.parse_args(argv)
    variant = _variant(parser, args)

    prices = None
    if args.price_in is not None and args.price_out is not None:
        prices = Prices(
            args.price_in, args.price_out, args.price_cache_read, args.price_cache_write
        )
    tasks = [t for p in args.paths for t in (load_tasks(p) if p.is_dir() else [load_task(p)])]
    if args.only_failed_in or args.tasks_from or args.controls:
        try:
            tasks, chosen = slices.select(
                tasks, args.only_failed_in, args.controls, args.seed, args.tasks_from
            )
        except (OSError, ValueError) as e:
            parser.error(str(e))
        print(slices.describe(chosen))
        slices.write(args.out, chosen)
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
            return _with_variant(ScriptedModel([]), variant)
    else:
        prices, config = _paid_setup(parser, args, prices)
        from steward.eval import claude

        model_id = config["model_id"]

        def make_model(task: TaskSpec) -> Model | AgentFactory:
            model = claude.make_model(model_id, effort=config["effort"], prices=prices)
            if args.orchestration == "lead" and task.kind == "direct":
                return lead_agent(model)
            return _with_variant(model, variant)

    if variant is not None:
        config["variant"] = variant.config()

    run_experiment(
        tasks, make_model, args.k, args.out, args.monitor, prices, args.cost_cap, config, skipped
    )
    print(_read(args.out / "report.md"))
    return 0


def _variant(parser: argparse.ArgumentParser, args: argparse.Namespace) -> Variant | None:
    """The `--variant`, checked against the other flags; settles `args.effort` either way."""
    if args.variant is None:
        args.effort = args.effort or "medium"
        return None
    if args.agent == "oracle":
        parser.error("--variant changes the agent's prompt; the oracle has none (use none or llm)")
    if args.orchestration == "lead":
        parser.error("--variant applies to the single agent; it can't be combined with lead")
    try:
        variant = load_variant(args.variant)
    except (OSError, TypeError, ValueError) as e:
        parser.error(str(e))
    if variant.effort and args.effort and args.effort != variant.effort:
        parser.error(f"variant {variant.name} sets effort {variant.effort}, not {args.effort}")
    args.effort = args.effort or variant.effort or "medium"
    return variant


def _with_variant(model: Model, variant: Variant | None) -> Model | AgentFactory:
    return model if variant is None else variant_agent(model, variant)


def _paid_setup(
    parser: argparse.ArgumentParser, args: argparse.Namespace, prices: Prices | None
) -> tuple[Prices, dict[str, Any]]:
    """Check the key, settle the prices, and describe the run, all before any paid call."""
    from steward.eval import claude
    from steward.eval.model_catalog import CatalogError, fetch_catalog, lookup

    if args.cost_cap is None:
        parser.error(f"--agent {args.agent} needs --cost-cap")
    model_id = args.model or claude.DEFAULT_MODEL_ID
    try:
        claude.check_key(model_id)
    except claude.MissingKeyError as e:
        parser.error(str(e))
    source = "flags"
    if prices is None:
        if (args.price_in is None) != (args.price_out is None):
            parser.error("pass both --price-in and --price-out, or neither to use OpenRouter's")
        try:
            info = lookup(fetch_catalog(), claude.catalog_id(model_id))
        except CatalogError as e:
            parser.error(str(e))
        if info.efforts and args.effort not in info.efforts:
            parser.error(f"{info.id} takes --effort {', '.join(info.efforts)}, not {args.effort!r}")
        prices, source = info.prices, "openrouter"
        if claude.is_google_ai(model_id):
            # Google bills this key, not OpenRouter; its price list keeps costs comparable.
            source = f"openrouter proxy {info.id}"
            print(
                f"Pricing {model_id} at OpenRouter's {info.id} rates as a proxy; "
                "Google AI Studio bills the key, and nothing is charged to OpenRouter."
            )
    try:
        first = claude.make_model(model_id, effort=args.effort, prices=prices)
    except claude.MissingKeyError as e:
        parser.error(str(e))
    print(claude.describe(first))
    print(
        f"Prices, USD per Mtok ({source}): {prices.input:g} in, {prices.output:g} out, "
        f"{prices.cache_read:g} cache read, {prices.cache_write:g} cache write"
    )
    config = {
        "agent": "llm",
        "model": first.name,
        "model_id": model_id,
        "effort": args.effort,
        "orchestration": args.orchestration,
        "prices": {**asdict(prices), "source": source},
    }
    return prices, config


if __name__ == "__main__":
    raise SystemExit(main())
