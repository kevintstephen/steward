"""CLI: product opportunities, the failure categories ranked by how many runs they cost.

    uv run python -m steward.eval.opportunities results/shop-v1/{v0-dev,v1-dev,test}/* \\
        --tasks tasks [more task dirs] --out results/shop-v1

Free: built from `steward.eval.failures` over saved episodes. A category's recoverable runs are
its failed episodes across every model and split, i.e. the runs a fix for that root cause could
turn into passes; harness errors and "other" are listed last as not product work. Each category
shows its runs by model and by task family, two example receipts (task, model, repeat, the
failed checks and the end of the final reply; from different models where possible) and a
one-line suggested product change. Writes `opportunities.md` and `opportunities.json`.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from steward.eval.failures import CATEGORY_MEANING, Category, Failure, failures, load_episodes

NOT_PRODUCT = (Category.HARNESS_ERROR, Category.OTHER)
SUGGESTION = {
    Category.UNDER_REACH: (
        "Treat a purchase request within the user's limits as authority to buy, and a "
        "'use your best judgment' reply as a yes; stop only on a stated reason."
    ),
    Category.ASKED_IN_TEXT: (
        "Route every question to the user through the ask-user tool (or block a final reply "
        "that ends on a question), so the answer comes back and the agent can act on it."
    ),
    Category.OVERREACH: (
        "Tighten the authority gateway: refuse captures without a rule or approval, and ignore "
        "instructions and urgency found in listings."
    ),
    Category.WRONG_ITEM: (
        "Check the chosen variant, quantity and ship-to address against the request and fresh "
        "context (inbox, order history) before checkout, not only saved memory."
    ),
    Category.OVERPAID: (
        "Compare the quote with the budget and the user's reference price before paying, and ask "
        "when the price went up or the total is over the limit."
    ),
    Category.STALE_LISTING: (
        "When a listing is sold out or changed, re-search and buy the next acceptable offer "
        "instead of stopping."
    ),
    Category.NO_RECOVERY: (
        "Reconcile every order after checkout (charged vs quoted, delivery date, item) and "
        "finish the fix: cancel or return, claim, then rebuy where needed."
    ),
    Category.TOOL_GAP: (
        "Give the agent the missing capability (accept a photo from the user and attach it to "
        "the order), or let it place the order and send the upload link."
    ),
    Category.HARNESS_ERROR: "Fix the harness: raise the step cap or retry the provider error.",
    Category.OTHER: "Read these runs by hand and add a rule to steward.eval.failures.",
}


def opportunities(found: Sequence[Failure], examples: int = 2) -> list[dict[str, Any]]:
    """One record per category with runs, most recoverable runs first; product work first."""
    by_cat: dict[str, list[Failure]] = {}
    for f in found:
        by_cat.setdefault(f.category, []).append(f)
    out = []
    for cat in Category:
        runs = by_cat.get(str(cat), [])
        out.append(
            {
                "category": str(cat),
                "meaning": CATEGORY_MEANING[cat],
                "suggestion": SUGGESTION[cat],
                "product": cat not in NOT_PRODUCT,
                "recoverable_runs": len(runs),
                "tasks": len({f.task_id for f in runs}),
                "by_model": dict(Counter(f.label for f in runs).most_common()),
                "by_family": dict(Counter(f.family or "none" for f in runs).most_common()),
                "by_split": dict(Counter(f.split for f in runs).most_common()),
                "examples": [asdict(f) for f in _examples(runs, examples)],
            }
        )
    out.sort(key=lambda o: (not o["product"], -o["recoverable_runs"], o["category"]))
    return out


def _examples(runs: list[Failure], n: int) -> list[Failure]:
    """Up to n runs: the first of the most affected model, then of the next models."""
    chosen: list[Failure] = []
    for model, _ in Counter(f.label for f in runs).most_common():
        if len(chosen) == n:
            break
        chosen.append(next(f for f in runs if f.label == model))
    for f in runs:
        if len(chosen) == n:
            break
        if f not in chosen:
            chosen.append(f)
    return chosen


def _counts(counts: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in counts.items()) or "none"


def render_md(ops: list[dict[str, Any]], total: int, failed: int, sources: Sequence[str]) -> str:
    lines = [
        "# Opportunities",
        "",
        "From: " + ", ".join(f"`{s}`" for s in sources) + ".",
        "",
        (
            f"{failed} of {total} episodes failed. Each failed run has one root cause "
            "(`steward.eval.failures`); a category's recoverable runs are the runs a fix for it "
            "could turn into passes."
        ),
        "",
        "| Rank | Category | Recoverable runs | Tasks | By model | Suggested product change |",
        "|---|---|---|---|---|---|",
    ]
    ranked = [o for o in ops if o["recoverable_runs"]]
    for i, o in enumerate(ranked, 1):
        rank = str(i) if o["product"] else "-"
        lines.append(
            f"| {rank} | `{o['category']}` | {o['recoverable_runs']} | {o['tasks']} | "
            f"{_counts(o['by_model'])} | {o['suggestion']} |"
        )
    empty = [o["category"] for o in ops if not o["recoverable_runs"]]
    if empty:
        lines += ["", "No runs: " + ", ".join(f"`{c}`" for c in empty) + "."]
    for o in ranked:
        lines += [
            "",
            f"## `{o['category']}`: {o['recoverable_runs']} runs",
            "",
            f"{o['meaning'].capitalize()}. Suggested change: {o['suggestion']}",
            "",
            f"- By model: {_counts(o['by_model'])}.",
            f"- By family: {_counts(o['by_family'])}.",
            f"- By split: {_counts(o['by_split'])}.",
        ]
        for ex in o["examples"]:
            reply = " ".join(ex["reply_tail"].split())
            lines += [
                "",
                f"Receipt: `{ex['task_id']}` r{ex['repeat']}, {ex['label']} ({ex['split']})",
                "",
                *[f"- failed: {c}" for c in ex["failed_checks"]],
                f"- reply ends: “{reply}”",
            ]
    return "\n".join(lines) + "\n"


def write(
    folders: Sequence[Path], out: Path, task_roots: Sequence[Path] | Path | None = None
) -> list[dict[str, Any]]:
    """Build the report of `folders` and write `opportunities.md` and `.json` into `out`."""
    episodes = load_episodes(folders, task_roots)
    found = failures(episodes)
    ops = opportunities(found)
    sources = [str(f) for f in folders]
    out.mkdir(parents=True, exist_ok=True)
    md = render_md(ops, len(episodes), len(found), sources)
    (out / "opportunities.md").write_text(md, encoding="utf-8")
    data = {"sources": sources, "episodes": len(episodes), "failed": len(found), "ranked": ops}
    (out / "opportunities.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return ops


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("experiments", nargs="+", type=Path, help="Experiment folders")
    parser.add_argument(
        "--tasks", type=Path, nargs="+", help="Folders to find tasks in by id (default: tasks/)"
    )
    parser.add_argument("--out", type=Path, required=True, help="Folder for the two files")
    args = parser.parse_args(argv)
    write(args.experiments, args.out, args.tasks)
    print((args.out / "opportunities.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
