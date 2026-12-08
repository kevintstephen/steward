"""`/bench`: the CommerceBench top five from `results/shop-v1/leaderboard.json`.

The file is `python -m steward.eval.leaderboard`'s JSON: `entries` holds one row per split, model
and slice. This reads only the overall rows and only the fields it shows (label, success and its
interval, cost per episode, tasks, episodes), so rows with more fields, or without some, still
work. Dev rows rank the models (three runs of every dev task); a model's held-out test success is
added when the file has it. The footer links `STEWARD_BENCH_URL` if set, else names the file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from steward.console.scenes import ROOT
from steward.telegram.bot import escape

BENCH_PATH = ROOT / "results" / "shop-v1" / "leaderboard.json"
URL_VAR = "STEWARD_BENCH_URL"
TOP = 5
NOT_MODELS = ("oracle", "do-nothing")  # the calibration agents, not models to rank
BUILD = "uv run python -m steward.eval.leaderboard <experiment folders> --out results/shop-v1"


def bench_text(path: Path = BENCH_PATH, url: str | None = None) -> str:
    """The reply to /bench, in Telegram HTML. Never raises for a missing or odd file."""
    url = (url if url is not None else os.environ.get(URL_VAR, "")).strip()
    where = url or _shown(_board(path))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return escape(
            f"No CommerceBench results here yet ({_shown(path)} is missing). Build them with {BUILD}"
        )
    except ValueError:
        return escape(f"The CommerceBench file ({_shown(path)}) couldn't be read.")
    entries = data.get("entries") if isinstance(data, dict) else None
    rows = [e for e in entries or [] if _overall(e)]
    if not rows:
        return escape(f"The CommerceBench file has no results yet. Full board: {where}")
    splits = [str(e.get("split")) for e in rows]
    split = "dev" if "dev" in splits else splits[0]
    ranked = sorted(
        (e for e in rows if str(e.get("split")) == split), key=lambda e: -float(e["success"])
    )[:TOP]
    test = {str(e["label"]): e for e in rows if split != "test" and e.get("split") == "test"}
    head = f"<b>CommerceBench top {len(ranked)}</b>"
    sizes = {(e.get("tasks"), e.get("episodes")) for e in ranked}
    if len(sizes) == 1 and None not in next(iter(sizes)):
        tasks, episodes = next(iter(sizes))
        head += escape(f" ({split}: {tasks} tasks, {episodes} runs per model)")
    else:
        head += escape(f" ({split} split)")
    lines = [head]
    for n, e in enumerate(ranked, 1):
        parts = [f"{n}. {e['label']}: {_success(e)}"]
        cost = e.get("cost_per_episode_usd")
        if isinstance(cost, (int, float)):
            parts.append(f"${cost:,.3f} per task run")
        held = test.get(str(e["label"]))
        if held is not None:
            parts.append(f"test {float(held['success']):.0%}")
        lines.append(escape(", ".join(parts)))
    lines.append("")
    lines.append(escape(f"Full board: {where}"))
    return "\n".join(lines)


def _overall(e: Any) -> bool:
    return (
        isinstance(e, dict)
        and e.get("by") == "overall"
        and bool(e.get("label"))
        and str(e["label"]).split(" (")[0] not in NOT_MODELS
        and isinstance(e.get("success"), (int, float))
    )


def _success(e: dict[str, Any]) -> str:
    ci = e.get("success_ci")
    text = f"{float(e['success']):.0%}"
    if (
        isinstance(ci, (list, tuple))
        and len(ci) == 2
        and all(isinstance(x, (int, float)) for x in ci)
    ):
        text += f" [{ci[0]:.0%}, {ci[1]:.0%}]"
    return text


def _board(path: Path) -> Path:
    """The page to open: the HTML board next to the JSON when there is one."""
    page = path.with_name("leaderboard.html")
    return page if page.is_file() else path


def _shown(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT.resolve()))
    except ValueError:
        return str(path)
