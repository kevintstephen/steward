"""CLI: a paired comparison of two saved experiments, e.g. a prompt variant against its baseline.

    uv run python -m steward.eval.compare runs/base runs/variant [--tasks tasks/dev/shop] \\
        [--out compare.md]

Only episodes both folders ran are compared, paired by (task, repeat); `--tasks` narrows them to
the task ids found in those task files or folders. The report (Markdown, plus JSON next to it)
gives each side's pass rate, per-task pass-count flips, an exact McNemar test on the paired
episodes (two-sided, on the discordant pairs), a 95% bootstrap interval of the difference in pass
rate that resamples tasks (each with all its paired repeats, as in `metrics.bootstrap_ci`), cost
and step deltas, and the regressed tasks with the candidate's failing checks. An episode's cost is
the provider-reported one from its trace, else its tokens at the folder's prices. If
`steward.eval.failures` is installed, failed episodes are also counted by failure category.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from math import comb
from pathlib import Path
from typing import Any

from steward.eval.braintrust_sync import label, resolve_prices
from steward.eval.experiment import _read, provider_cost
from steward.eval.metrics import EpisodeRecord, bootstrap_ci
from steward.tasks.spec import load_task, load_tasks

Key = tuple[str, int]  # (task id, repeat)


@dataclass
class Side:
    """One saved experiment: its episodes by (task, repeat) and each episode's cost, if known."""

    folder: Path
    label: str
    config: dict[str, Any]
    records: dict[Key, EpisodeRecord]
    costs: dict[Key, float | None]


def load_side(folder: Path) -> Side:
    folder = Path(folder)
    config_path = folder / "config.json"
    config = json.loads(_read(config_path)) if config_path.exists() else {}
    prices = resolve_prices(config)
    records: dict[Key, EpisodeRecord] = {}
    costs: dict[Key, float | None] = {}
    for path in sorted(folder.glob("*/r*.episode.json")):
        r = EpisodeRecord.model_validate_json(_read(path))
        key = (r.task_id, r.repeat)
        records[key] = r
        reported = provider_cost(path.with_name(f"r{r.repeat}.trace.jsonl"))
        costs[key] = (
            reported if reported is not None else (prices.cost(r.usage) if prices else None)
        )
    if not records:
        raise ValueError(f"{folder}: no saved episodes")
    return Side(folder, label(config, folder.name), config, records, costs)


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value for `b` and `c` discordant pairs (binomial, p = 1/2)."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(comb(n, i) for i in range(min(b, c) + 1)) / 2**n
    return min(1.0, 2 * tail)


@dataclass
class TaskFlip:
    task_id: str
    repeats: int  # paired repeats of this task
    baseline_passes: int
    candidate_passes: int
    status: str  # "improved", "regressed" or "same"
    failing_checks: dict[str, int] = field(default_factory=dict)  # candidate's, check -> episodes


@dataclass
class Comparison:
    baseline: str
    candidate: str
    baseline_label: str
    candidate_label: str
    config_differences: list[str]
    tasks: int
    pairs: int
    unpaired_baseline: int
    unpaired_candidate: int
    baseline_pass_rate: float | None
    candidate_pass_rate: float | None
    difference: float | None
    difference_ci: tuple[float, float] | None
    both_passed: int
    both_failed: int
    regressed_episodes: int  # baseline passed, candidate failed (McNemar b)
    improved_episodes: int  # baseline failed, candidate passed (McNemar c)
    mcnemar_p: float
    improved_tasks: int
    regressed_tasks: int
    same_tasks: int
    baseline_cost_per_episode: float | None
    candidate_cost_per_episode: float | None
    cost_delta_per_episode: float | None
    baseline_mean_steps: float | None
    candidate_mean_steps: float | None
    steps_delta: float | None
    flips: list[TaskFlip]
    failure_categories: dict[str, dict[str, int]] | None = None  # category -> side -> episodes
    failure_categories_note: str | None = None


def compare(
    baseline: Side,
    candidate: Side,
    task_ids: set[str] | None = None,
    resamples: int = 2000,
    seed: int = 0,
) -> Comparison:
    """Compare the episodes both sides ran (optionally only tasks in `task_ids`)."""

    def keep(k: Key) -> bool:
        return task_ids is None or k[0] in task_ids

    base_keys = {k for k in baseline.records if keep(k)}
    cand_keys = {k for k in candidate.records if keep(k)}
    pairs = sorted(base_keys & cand_keys)
    outcomes = [(baseline.records[k].passed, candidate.records[k].passed) for k in pairs]

    by_task: dict[str, list[Key]] = {}
    for k in pairs:
        by_task.setdefault(k[0], []).append(k)
    flips = []
    for task_id, keys in by_task.items():
        b = sum(baseline.records[k].passed for k in keys)
        c = sum(candidate.records[k].passed for k in keys)
        status = "improved" if c > b else "regressed" if c < b else "same"
        failing: Counter[str] = Counter()
        for k in keys:
            failing.update(ch.check for ch in candidate.records[k].checks if not ch.passed)
        flips.append(TaskFlip(task_id, len(keys), b, c, status, dict(failing)))

    groups = [
        [(baseline.records[k].passed, candidate.records[k].passed) for k in keys]
        for keys in by_task.values()
    ]
    if len(groups) == 1:
        groups = [[o] for o in groups[0]]  # one task: resample its episodes instead

    def diff(items: list[tuple[bool, bool]]) -> float:
        return statistics.fmean(c for _, c in items) - statistics.fmean(b for b, _ in items)

    b_rate = _mean([b for b, _ in outcomes])
    c_rate = _mean([c for _, c in outcomes])
    b_cost, c_cost = _mean_known(baseline.costs, pairs), _mean_known(candidate.costs, pairs)
    b_steps = _mean([baseline.records[k].steps for k in pairs])
    c_steps = _mean([candidate.records[k].steps for k in pairs])
    categories, note = _failure_categories(baseline, candidate, pairs)
    return Comparison(
        baseline=str(baseline.folder),
        candidate=str(candidate.folder),
        baseline_label=baseline.label,
        candidate_label=candidate.label,
        config_differences=_differences(baseline.config, candidate.config),
        tasks=len(by_task),
        pairs=len(pairs),
        unpaired_baseline=len(base_keys - cand_keys),
        unpaired_candidate=len(cand_keys - base_keys),
        baseline_pass_rate=b_rate,
        candidate_pass_rate=c_rate,
        difference=None if b_rate is None or c_rate is None else c_rate - b_rate,
        difference_ci=bootstrap_ci(groups, diff, resamples, seed=seed) if pairs else None,
        both_passed=sum(b and c for b, c in outcomes),
        both_failed=sum(not b and not c for b, c in outcomes),
        regressed_episodes=sum(b and not c for b, c in outcomes),
        improved_episodes=sum(c and not b for b, c in outcomes),
        mcnemar_p=mcnemar_exact(
            sum(b and not c for b, c in outcomes), sum(c and not b for b, c in outcomes)
        ),
        improved_tasks=sum(f.status == "improved" for f in flips),
        regressed_tasks=sum(f.status == "regressed" for f in flips),
        same_tasks=sum(f.status == "same" for f in flips),
        baseline_cost_per_episode=b_cost,
        candidate_cost_per_episode=c_cost,
        cost_delta_per_episode=None if b_cost is None or c_cost is None else c_cost - b_cost,
        baseline_mean_steps=b_steps,
        candidate_mean_steps=c_steps,
        steps_delta=None if b_steps is None or c_steps is None else c_steps - b_steps,
        flips=flips,
        failure_categories=categories,
        failure_categories_note=note,
    )


def _mean(values: Sequence[float]) -> float | None:
    return statistics.fmean(values) if values else None


def _mean_known(costs: dict[Key, float | None], keys: Sequence[Key]) -> float | None:
    """Mean cost over `keys`; None if any is unknown, so a partial sum never looks cheap."""
    values = [costs.get(k) for k in keys]
    if not values or any(v is None for v in values):
        return None
    return statistics.fmean(v for v in values if v is not None)


def _differences(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    """Config keys whose values differ; prices change cost, not behavior, so they're left out."""
    return sorted(k for k in a.keys() | b.keys() if k != "prices" and a.get(k) != b.get(k))


def _categorizer() -> tuple[Callable[[EpisodeRecord], Any] | None, str | None]:
    """`steward.eval.failures`' classifier, if that module exists; else (None, why not)."""
    try:
        from steward.eval import failures  # type: ignore[attr-defined]
    except ImportError:
        return None, None
    for name in ("classify_record", "classify_episode", "classify", "categorize"):
        fn = getattr(failures, name, None)
        if callable(fn):
            return fn, None
    return None, "steward.eval.failures has no classify function; categories skipped"


def _categories_of(result: Any) -> list[str]:
    """A classifier's answer as category names: a string, a list, or objects with `.category`."""
    if result is None:
        return []
    if isinstance(result, str):
        return [result]
    if isinstance(result, dict):
        result = result.get("categories", result.get("category", []))
        return _categories_of(result)
    if hasattr(result, "category"):
        return _categories_of(result.category)
    if hasattr(result, "categories"):
        return _categories_of(result.categories)
    return [c for item in result for c in _categories_of(item)]


def _failure_categories(
    baseline: Side, candidate: Side, pairs: Sequence[Key]
) -> tuple[dict[str, dict[str, int]] | None, str | None]:
    classify, note = _categorizer()
    if classify is None:
        return None, note
    counts: dict[str, dict[str, int]] = {}
    try:
        for side_name, side in (("baseline", baseline), ("candidate", candidate)):
            for k in pairs:
                r = side.records[k]
                if r.passed:
                    continue
                for category in dict.fromkeys(_categories_of(classify(r))):
                    row = counts.setdefault(category, {"baseline": 0, "candidate": 0})
                    row[side_name] += 1
    except Exception as e:  # noqa: BLE001 - another module's API; the rest of the report stands
        return None, f"steward.eval.failures could not classify: {type(e).__name__}: {e}"
    return dict(sorted(counts.items())), None


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.0%}"


def _pp(v: float | None) -> str:
    return "n/a" if v is None else f"{v * 100:+.1f} pp"


def _usd(v: float | None, signed: bool = False) -> str:
    if v is None:
        return "n/a"
    v = round(v, 4) + 0.0  # + 0.0 turns -0.0 into 0.0, so a tiny delta isn't shown as "-$0"
    return f"{'+' if signed and v >= 0 else '-' if v < 0 else ''}${abs(v):,.4f}"


def _num(v: float | None, signed: bool = False) -> str:
    return "n/a" if v is None else (f"{v:+.2f}" if signed else f"{v:.2f}")


def headline(c: Comparison) -> str:
    """One line: the rates, the difference with its interval, and the McNemar p-value."""
    ci = c.difference_ci
    interval = f" [{_pp(ci[0])}, {_pp(ci[1])}]" if ci else ""
    return (
        f"{c.candidate_label} vs {c.baseline_label}: {_pct(c.candidate_pass_rate)} vs "
        f"{_pct(c.baseline_pass_rate)} over {c.pairs} paired episodes ({c.tasks} tasks), "
        f"difference {_pp(c.difference)}{interval}; McNemar p = {c.mcnemar_p:.3g} "
        f"({c.improved_episodes} improved, {c.regressed_episodes} regressed episodes)"
    )


def render(c: Comparison) -> str:
    lines = [
        "# Paired comparison",
        "",
        (
            f"Baseline `{c.baseline}` ({c.baseline_label}); candidate `{c.candidate}` "
            f"({c.candidate_label})."
        ),
        "",
        headline(c) + ".",
        "",
    ]
    if c.config_differences:
        lines += [f"Configs differ in: {', '.join(c.config_differences)}.", ""]
    if c.unpaired_baseline or c.unpaired_candidate:
        lines += [
            (
                f"Left out, unpaired: {c.unpaired_baseline} baseline and "
                f"{c.unpaired_candidate} candidate episodes."
            ),
            "",
        ]
    lines += [
        "| | Baseline | Candidate | Delta |",
        "|---|---|---|---|",
        _row(
            "Pass rate", _pct(c.baseline_pass_rate), _pct(c.candidate_pass_rate), _pp(c.difference)
        ),
        _row(
            "Cost / episode",
            _usd(c.baseline_cost_per_episode),
            _usd(c.candidate_cost_per_episode),
            _usd(c.cost_delta_per_episode, True),
        ),
        _row(
            "Mean steps",
            _num(c.baseline_mean_steps),
            _num(c.candidate_mean_steps),
            _num(c.steps_delta, True),
        ),
        "",
        "## Paired episodes",
        "",
        "| | Candidate passed | Candidate failed |",
        "|---|---|---|",
        f"| Baseline passed | {c.both_passed} | {c.regressed_episodes} |",
        f"| Baseline failed | {c.improved_episodes} | {c.both_failed} |",
        "",
        (
            f"Exact McNemar test (two-sided, {c.improved_episodes + c.regressed_episodes} "
            f"discordant pairs): p = {c.mcnemar_p:.3g}. Bootstrap 95% interval of the "
            f"difference, resampling tasks: {_ci(c.difference_ci)}."
        ),
        "",
        "## Tasks",
        "",
        (
            f"{c.improved_tasks} improved, {c.regressed_tasks} regressed, {c.same_tasks} same "
            "(by pass count over the paired repeats)."
        ),
        "",
        "| Task | Repeats | Baseline passes | Candidate passes | Change |",
        "|---|---|---|---|---|",
    ]
    order = {"regressed": 0, "improved": 1, "same": 2}
    for f in sorted(c.flips, key=lambda f: (order[f.status], f.task_id)):
        lines.append(
            f"| {f.task_id} | {f.repeats} | {f.baseline_passes} | {f.candidate_passes} "
            f"| {f.status} |"
        )
    regressed = [f for f in c.flips if f.status == "regressed"]
    lines += ["", "## Regressed tasks", ""]
    if not regressed:
        lines.append("None.")
    for f in sorted(regressed, key=lambda f: f.task_id):
        checks = "; ".join(f"{name} ({n} of {f.repeats})" for name, n in f.failing_checks.items())
        lines.append(
            f"- {f.task_id}: {f.baseline_passes} -> {f.candidate_passes} passes. "
            f"Failing checks: {checks or 'none recorded'}."
        )
    if c.failure_categories is not None or c.failure_categories_note:
        lines += ["", "## Failure categories", ""]
        if c.failure_categories_note:
            lines.append(c.failure_categories_note + ".")
        if c.failure_categories:
            lines += ["| Category | Baseline | Candidate | Delta |", "|---|---|---|---|"]
            for name, row in c.failure_categories.items():
                delta = row["candidate"] - row["baseline"]
                lines.append(f"| {name} | {row['baseline']} | {row['candidate']} | {delta:+d} |")
    return "\n".join(lines) + "\n"


def _row(*cells: str) -> str:
    return "| " + " | ".join(cells) + " |"


def _ci(ci: tuple[float, float] | None) -> str:
    return "n/a" if ci is None else f"[{_pp(ci[0])}, {_pp(ci[1])}]"


def task_ids_in(paths: Sequence[Path]) -> set[str]:
    return {t.id for p in paths for t in (load_tasks(p) if p.is_dir() else [load_task(p)])}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("baseline", type=Path, help="Saved experiment folder (the reference)")
    parser.add_argument("candidate", type=Path, help="Saved experiment folder (the change)")
    parser.add_argument("--tasks", type=Path, nargs="+", help="Only tasks in these files/folders")
    parser.add_argument("--out", type=Path, default=Path("compare.md"), help="Markdown report")
    parser.add_argument("--seed", type=int, default=0, help="Bootstrap seed")
    args = parser.parse_args(argv)
    try:
        base, cand = load_side(args.baseline), load_side(args.candidate)
    except (OSError, ValueError) as e:
        parser.error(str(e))
    result = compare(base, cand, task_ids_in(args.tasks) if args.tasks else None, seed=args.seed)
    if not result.pairs:
        parser.error("the two folders share no (task, repeat) episodes")
    text = render(result)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    args.out.with_suffix(".json").write_text(json.dumps(asdict(result), indent=2), encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
