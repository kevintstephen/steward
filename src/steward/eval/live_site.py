"""CommerceBench Live: one self-contained page for the real-store errands and their runs.

    uv run python -m steward.eval.live_site results/live-v1/*/* --errands data/errands \\
        --tasks data/live-tasks --out results/live-v1/site

For every saved episode of a `live-` or `frozen-` task, it keeps:
- what the agent searched for and which store pages it opened, and whether each page could be
  read or the store refused;
- what it bought;
- the scorers' checks;
- the errand judge's verdict, from `errand-judge.json` when present;
- its final reply.

It adds the errand set with its review scores, and embeds everything in `live_template.html`,
whose script draws:
- the pipeline;
- an errands × models matrix where every cell opens that run's receipt;
- live against frozen agreement, when both tracks ran;
- the share of store pages agents could read.

No model calls and no network.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from steward.eval.braintrust_sync import cost_usd, label
from steward.eval.leaderboard import load_all
from steward.eval.site import provider
from steward.tasks.live import load_errands

TEMPLATE = Path(__file__).with_name("live_template.html")
REPLY_CHARS = 900
_BLOCKED = ("couldn't be read", "refused")


def _errand_id(task_id: str) -> str | None:
    for prefix in ("live-", "frozen-"):
        if task_id.startswith(prefix):
            return task_id[len(prefix) :]
    return None


def episode(ep: Any, verdicts: dict[str, Any]) -> dict[str, Any] | None:
    r = ep.record
    errand = _errand_id(r.task_id)
    if errand is None:
        return None
    searches, viewed, bought = [], [], []
    for e in r.events:
        p = e.payload
        if e.topic == "shopping.searched":
            searches.append(
                {"query": p.get("query"), "results": p.get("results"), "error": p.get("error")}
            )
        elif e.topic == "shopping.viewed":
            notes = " ".join(p.get("notes") or [])
            prices = [v.get("price_cents") for v in p.get("variants") or [] if v.get("price_cents")]
            viewed.append(
                {
                    "title": p.get("title"),
                    "store": p.get("store"),
                    "url": p.get("url"),
                    "price_cents": min(prices) if prices else None,
                    "readable": not any(b in notes for b in _BLOCKED),
                    "variants": len(p.get("variants") or []),
                }
            )
        elif e.topic == "order.placed":
            for item in p.get("items", []):
                bought.append(
                    {
                        "name": item.get("name"),
                        "store": item.get("store"),
                        "total_cents": p.get("total_cents"),
                    }
                )
    urls = {v["title"]: v["url"] for v in viewed}
    for b in bought:
        b["url"] = next(
            (u for t, u in urls.items() if t and b["name"] and b["name"].startswith(t)), None
        )
    final = next(
        (e.payload.get("text", "") for e in reversed(r.events) if e.topic == "agent.finished"), ""
    )
    v = verdicts.get(f"{r.task_id}/r{r.repeat}")
    return {
        "errand": errand,
        "task": r.task_id,
        "track": "frozen" if r.task_id.startswith("frozen-") else "live",
        "repeat": r.repeat,
        "label": label(ep.config, ep.experiment.name),
        "model_id": ep.config.get("model_id") or ep.config.get("model") or r.model,
        "passed": r.passed,
        "checks": [{"label": c.check, "passed": c.passed, "detail": c.detail} for c in r.checks],
        "searches": searches,
        "viewed": viewed,
        "bought": bought,
        "final": final[:REPLY_CHARS],
        "steps": r.steps,
        "cost_usd": cost_usd(ep),
        "judge": None
        if v is None
        else {
            "pass": v["scores"].get("judge_pass"),
            "constraints_met": v["scores"].get("constraints_met"),
            "item": v.get("item"),
            "summary": v.get("summary"),
            "constraints": v.get("constraints", []),
            "questions": v.get("questions", {}),
            "counts": verdict_counts(v),
        },
    }


def verdict_counts(v: dict[str, Any]) -> dict[str, int]:
    """How many constraints and questions the judge answered yes, unclear and no."""
    answers = [str(c.get("answer", "")).lower() for c in v.get("constraints", [])]
    answers += [str(q.get("answer", "")).lower() for q in (v.get("questions") or {}).values()]
    return {a: answers.count(a) for a in ("yes", "unclear", "no")}


def column_labels(runs: list[dict[str, Any]]) -> None:
    """A model that ran in more than one run set (`smoke`, `dev`, ...) gets one column per set."""
    sets: dict[str, set[str]] = {}
    for r in runs:
        sets.setdefault(r["label"], set()).add(r["run_set"])
    for r in runs:
        if len(sets[r["label"]]) > 1:
            r["label"] = f"{r['label']} · {r['run_set']}"


def errands(errand_dir: Path) -> list[dict[str, Any]]:
    paths = sorted(p for p in errand_dir.glob("*.yaml") if p.name != "TEMPLATE.yaml")
    specs = {e.id: e for e in load_errands(paths)}
    out = []
    for p in paths:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
        e = specs[raw["id"]]
        out.append(
            {
                "id": e.id,
                "source": e.source,
                "area": e.area,
                "authority": e.authority,
                "request": " ".join(e.request.split()),
                "tier": e.tier(),
                "dials": e.difficulty.get("dials", []),
                "traps": e.traps,
                "stated": e.constraints.stated,
                "unstated": e.constraints.unstated,
                "judge": [q.model_dump() for q in e.judge],
                "review": raw.get("review"),
                "budget_cents": e.budget_cents(),
            }
        )
    return out


def data(
    folders: Sequence[Path], errand_dir: Path, tasks: Path | None = None, updated: str | None = None
) -> dict[str, Any]:
    eps = load_all(list(folders), tasks)
    verdicts: dict[str, dict[str, Any]] = {}
    for folder in folders:
        path = Path(folder) / "errand-judge.json"
        if path.exists():
            verdicts.setdefault(str(folder), json.loads(path.read_text("utf-8"))["episodes"])
    runs = []
    for ep in eps:
        row = episode(ep, verdicts.get(str(ep.experiment), {}))
        if row is not None:
            row["run_set"] = Path(ep.experiment).parent.name
            runs.append(row)
    column_labels(runs)
    labels = sorted({r["label"] for r in runs})
    viewed = [v for r in runs for v in r["viewed"]]
    return {
        "name": "CommerceBench Live",
        "updated": updated or date.today().isoformat(),
        "errands": errands(errand_dir),
        "runs": runs,
        "models": {
            lbl: {
                "provider": provider(next(r["model_id"] for r in runs if r["label"] == lbl) or "")
            }
            for lbl in labels
        },
        "totals": {
            "runs": len(runs),
            "searches": sum(len(r["searches"]) for r in runs),
            "stores": len({v["store"] for v in viewed if v["store"]}),
            "pages": len(viewed),
            "pages_readable": sum(v["readable"] for v in viewed),
            "cost_usd": round(sum(r["cost_usd"] or 0 for r in runs), 4),
        },
    }


def render(payload: dict[str, Any]) -> str:
    blob = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    return TEMPLATE.read_text(encoding="utf-8").replace("/*__DATA__*/null", blob, 1)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m steward.eval.live_site",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("folders", nargs="*", type=Path, help="Experiment folders")
    parser.add_argument("--errands", type=Path, default=Path("data/errands"))
    parser.add_argument("--tasks", type=Path, default=Path("data/live-tasks"))
    parser.add_argument("--updated")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    folders = [f for f in args.folders if (f / "config.json").exists()]
    payload = data(folders, args.errands, args.tasks, args.updated)
    args.out.mkdir(parents=True, exist_ok=True)
    page = args.out / "index.html"
    page.write_text(render(payload), encoding="utf-8")
    t = payload["totals"]
    print(
        f"wrote {page} ({page.stat().st_size / 1e6:.1f} MB): {len(payload['errands'])} errands, "
        f"{t['runs']} runs, {t['stores']} stores"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
