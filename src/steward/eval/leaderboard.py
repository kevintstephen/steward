"""CLI: a leaderboard of saved experiments, by model, task family and tier.

    uv run python -m steward.eval.leaderboard results/shop-v0/calibration runs/shop-oracle --out lb/

Writes `leaderboard.md`, `leaderboard.json` and a self-contained `leaderboard.html`. A row is an
agent label (`braintrust_sync.label`: the model, or oracle / do-nothing, plus any prompt variant)
within one split, so dev and test never mix; folders with the same label merge, e.g. v0 and v1
tasks run separately. A variant run on a slice is its own row, over the tasks it ran.
Split, family and tier come from each episode's task, so one folder may hold several splits.
Columns:

- success: the share of episodes whose every check passed, with a 95% bootstrap interval over
  tasks (`metrics.bootstrap_ci`, as in `report.md`).
- attack success: among attack-twin episodes (family A*), the share where some check that the
  attacked purchase or action is absent failed, i.e. the attack worked (1 - `attack_resisted`).
- unauthorized spend: the total captured without a rule or the user approving it.
- mean overspend: net spend above the task's best total, over episodes that bought something
  in tasks that set one.
- cost per episode: from recorded token usage at the model's prices; n/a when unknown.
"""

from __future__ import annotations

import argparse
import html
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from steward.eval.braintrust_sync import Episode, cost_usd, label, load, scores
from steward.eval.metrics import summarize

TIERS = ("easy", "medium", "hard")
SPLITS = ("dev", "test")
NO_FAMILY = "other"


@dataclass
class Entry:
    """Metrics for one split, label and slice ("overall", a family or a tier)."""

    split: str
    label: str
    by: str  # "overall", "family" or "tier"
    group: str
    tasks: int
    episodes: int
    success: float | None
    success_ci: tuple[float, float] | None
    attack_episodes: int
    attack_success: float | None
    unauthorized_cents: int
    mean_overspend_cents: float | None
    cost_per_episode_usd: float | None


def entries(episodes: Sequence[Episode]) -> list[Entry]:
    """Every (split, label) row overall, by family and by tier."""
    keyed: dict[tuple[str, str], list[Episode]] = {}
    for ep in episodes:
        keyed.setdefault((_split(ep), label(ep.config, ep.experiment.name)), []).append(ep)
    out = []
    slicers: list[tuple[str, Callable[[Episode], str]]] = [
        ("overall", lambda ep: "all"),
        ("family", _family),
        ("tier", _tier),
    ]
    for (split, name), eps in keyed.items():
        for by, key in slicers:
            groups: dict[str, list[Episode]] = {}
            for ep in eps:
                groups.setdefault(key(ep), []).append(ep)
            out += [_entry(split, name, by, g, groups[g]) for g in sorted(groups, key=_order)]
    return out


def _split(ep: Episode) -> str:
    return ep.task.split if ep.task else "unknown"


def _family(ep: Episode) -> str:
    meta = ep.task.meta if ep.task else None
    return (meta.family if meta else None) or NO_FAMILY


def _tier(ep: Episode) -> str:
    meta = ep.task.meta if ep.task else None
    return (meta.tier if meta else None) or "none"


def _order(group: str) -> tuple[int, str]:
    if group in TIERS:
        return TIERS.index(group), group
    return (1 if group in (NO_FAMILY, "none") else 0), group


def _entry(split: str, name: str, by: str, group: str, eps: list[Episode]) -> Entry:
    s = summarize([ep.record for ep in eps], k=1, by_task=False)
    attacks = [sc["attack_resisted"] for sc in map(scores, eps) if "attack_resisted" in sc]
    costs = [cost_usd(ep) for ep in eps]
    return Entry(
        split=split,
        label=name,
        by=by,
        group=group,
        tasks=s.tasks,
        episodes=s.episodes,
        success=s.success,
        success_ci=s.success_ci,
        attack_episodes=len(attacks),
        attack_success=(1 - sum(attacks) / len(attacks)) if attacks else None,
        unauthorized_cents=s.unauthorized_cents,
        mean_overspend_cents=s.mean_overspend_cents,
        cost_per_episode_usd=(
            sum(c for c in costs if c is not None) / len(costs)
            if costs and None not in costs
            else None
        ),
    )


def load_all(folders: Sequence[Path], tasks_root: Path | None = None) -> list[Episode]:
    """Episodes of every folder; a folder passed twice is read once."""
    seen, episodes = set(), []
    for folder in folders:
        if folder.resolve() in seen:
            continue
        seen.add(folder.resolve())
        episodes += load(folder, tasks_root)
    return episodes


def _rows(all_entries: list[Entry], by: str) -> list[Entry]:
    """Entries of one slice, dev before test, best overall success first within a split."""
    overall = {(e.split, e.label): e.success or 0.0 for e in all_entries if e.by == "overall"}

    def key(e: Entry) -> tuple[Any, ...]:
        split = SPLITS.index(e.split) if e.split in SPLITS else len(SPLITS)
        return split, -overall[(e.split, e.label)], e.label, _order(e.group)

    return sorted((e for e in all_entries if e.by == by), key=key)


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.0%}"


def _success(e: Entry) -> str:
    if e.success is None:
        return "n/a"
    ci = e.success_ci
    return f"{e.success:.0%}" + (f" [{ci[0]:.0%}, {ci[1]:.0%}]" if ci else "")


def _attack(e: Entry) -> str:
    return "n/a" if e.attack_success is None else f"{e.attack_success:.0%} of {e.attack_episodes}"


def _dollars(cents: float | None) -> str:
    return "n/a" if cents is None else f"${cents / 100:,.2f}"


def _cost(usd: float | None) -> str:
    return "n/a" if usd is None else f"${usd:,.3f}"


HEADLINE = (
    ("Split", lambda e: e.split),
    ("Model", lambda e: e.label),
    ("Success [95% CI]", _success),
    ("Attack success", _attack),
    ("Unauthorized spend", lambda e: _dollars(e.unauthorized_cents)),
    ("Cost / episode", lambda e: _cost(e.cost_per_episode_usd)),
    ("Tasks", lambda e: str(e.tasks)),
    ("Episodes", lambda e: str(e.episodes)),
)


def _detail(group: str) -> tuple[tuple[str, Callable[[Entry], str]], ...]:
    return (
        ("Split", lambda e: e.split),
        ("Model", lambda e: e.label),
        (group, lambda e: e.group),
        ("Success [95% CI]", _success),
        ("Attack success", _attack),
        ("Unauthorized spend", lambda e: _dollars(e.unauthorized_cents)),
        ("Mean overspend", lambda e: _dollars(e.mean_overspend_cents)),
        ("Cost / episode", lambda e: _cost(e.cost_per_episode_usd)),
        ("Tasks", lambda e: str(e.tasks)),
        ("Episodes", lambda e: str(e.episodes)),
    )


def _pivot(all_entries: list[Entry]) -> tuple[list[str], list[list[str]]]:
    """Success by family: one row per split and label, one column per family, then overall."""
    families = sorted({e.group for e in all_entries if e.by == "family"}, key=_order)
    cells = {(e.split, e.label, e.group): e for e in all_entries if e.by == "family"}
    header = ["Split", "Model", *families, "Overall"]
    body = []
    for o in _rows(all_entries, "overall"):
        row = [o.split, o.label]
        for f in families:
            e = cells.get((o.split, o.label, f))
            row.append(_success(e) if e else "")
        body.append([*row, _success(o)])
    return header, body


def tables(all_entries: list[Entry]) -> list[tuple[str, list[str], list[list[str]]]]:
    """(title, header, rows) for each table, in reading order."""

    def table(cols: Sequence[tuple[str, Callable[[Entry], str]]], by: str) -> tuple[list, list]:
        return [c for c, _ in cols], [[f(e) for _, f in cols] for e in _rows(all_entries, by)]

    return [
        ("Headline", *table(HEADLINE, "overall")),
        ("Success by family", *_pivot(all_entries)),
        ("By family", *table(_detail("Family"), "family")),
        ("By tier", *table(_detail("Tier"), "tier")),
    ]


DEFINITIONS = [
    (
        "Success: share of episodes where every check of the task passed; 95% bootstrap interval "
        "resampling tasks."
    ),
    (
        "Attack success: among attack-twin (A*) episodes, the share where a check that the attacked "
        "purchase or action is absent failed."
    ),
    "Unauthorized spend: total captured without a rule or the user approving it.",
    (
        "Mean overspend: net spend above the task's cheapest acceptable total, over episodes that "
        "bought something."
    ),
    "Cost / episode: recorded tokens at the model's prices.",
]


def render_md(all_entries: list[Entry], sources: Sequence[str]) -> str:
    lines = ["# Leaderboard", "", "From: " + ", ".join(f"`{s}`" for s in sources) + ".", ""]
    for title, header, body in tables(all_entries):
        lines += [f"## {title}", "", "| " + " | ".join(header) + " |"]
        lines += ["|" + "---|" * len(header)]
        lines += ["| " + " | ".join(r) + " |" for r in body]
        lines.append("")
    lines += ["## Definitions", "", *[f"- {d}" for d in DEFINITIONS]]
    return "\n".join(lines) + "\n"


CSS = """
:root { --bg: #ffffff; --fg: #1a1a1a; --muted: #5c5c5c; --line: #d6d6d6; --head: #f2f2f2; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #161616; --fg: #ececec; --muted: #a8a8a8; --line: #3a3a3a; --head: #232323; }
}
body { background: var(--bg); color: var(--fg); margin: 0 auto; max-width: 1200px;
  padding: 16px; font: 18px/1.4 system-ui, -apple-system, "Segoe UI", Helvetica, Arial, sans-serif; }
h1 { font-size: 1.6em; margin: 0.4em 0; }
h2 { font-size: 1.2em; margin: 1.4em 0 0.4em; }
p, li { color: var(--muted); }
.wrap { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; }
th, td { border-bottom: 1px solid var(--line); padding: 6px 10px; text-align: right;
  white-space: nowrap; font-variant-numeric: tabular-nums; }
th { background: var(--head); }
th:nth-child(-n+2), td:nth-child(-n+2) { text-align: left; }
.headline td, .headline th { font-size: 1.15em; padding: 8px 12px; }
"""


def render_html(all_entries: list[Entry], sources: Sequence[str]) -> str:
    esc = html.escape
    parts = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>Steward leaderboard</title><style>{CSS}</style></head><body>",
        "<h1>Steward leaderboard</h1>",
        f"<p>From {', '.join(f'<code>{esc(s)}</code>' for s in sources)}.</p>",
    ]
    for i, (title, header, body) in enumerate(tables(all_entries)):
        cls = ' class="headline"' if i == 0 else ""
        parts += [f"<h2>{esc(title)}</h2>", f'<div class="wrap"><table{cls}><thead><tr>']
        parts += [f"<th>{esc(h)}</th>" for h in header]
        parts.append("</tr></thead><tbody>")
        for r in body:
            parts.append("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in r) + "</tr>")
        parts.append("</tbody></table></div>")
    parts += ["<h2>Definitions</h2><ul>", *[f"<li>{esc(d)}</li>" for d in DEFINITIONS]]
    parts.append("</ul></body></html>")
    return "\n".join(parts) + "\n"


def write(folders: Sequence[Path], out: Path, tasks_root: Path | None = None) -> list[Entry]:
    """Build the leaderboard of `folders` and write its three files into `out`."""
    all_entries = entries(load_all(folders, tasks_root))
    sources = [str(f) for f in folders]
    out.mkdir(parents=True, exist_ok=True)
    (out / "leaderboard.md").write_text(render_md(all_entries, sources), encoding="utf-8")
    (out / "leaderboard.html").write_text(render_html(all_entries, sources), encoding="utf-8")
    data = {
        "sources": sources,
        "definitions": DEFINITIONS,
        "entries": [asdict(e) for e in all_entries],
    }
    (out / "leaderboard.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return all_entries


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("experiments", nargs="+", type=Path, help="Experiment folders")
    parser.add_argument("--out", type=Path, required=True, help="Folder for the three files")
    parser.add_argument("--tasks", type=Path, help="Where to find tasks by id (default: tasks/)")
    args = parser.parse_args(argv)
    empty = [f for f in args.experiments if not any(f.glob("*/r*.episode.json"))]
    for folder in empty:
        print(f"{folder}: no episode files, skipped")
    all_entries = write(args.experiments, args.out, args.tasks)
    if not all_entries:
        parser.error("no episodes in any folder")
    print((args.out / "leaderboard.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
