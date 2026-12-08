"""CommerceBench's real-store errands in Braintrust: the errand set, its review, and live runs.

    uv run --with braintrust==0.52.0 --env-file .env python -m steward.eval.errands_braintrust \\
        dataset data/errands                         # errands -> dataset commercebench-errands
    ... review data/errands [--model anthropic/claude-opus-5.5] [--cap 0.40]
                                                    # a strong model scores each errand
    ... experiment results/live-v1/<run> --tasks tasks/live
                                                    # a live run, with errand-judge scores

The loop this supports: draft an errand, review it with a strong model, run it live on a cheap
model, read the runs in Braintrust, then revise or drop the errand. An errand that every model
passes, or that no correct purchase could pass, is not doing its job.

`review` asks the model to score each errand from 1 to 5:
- realism: would someone hand this to an assistant?
- gradability: do the `grade` checks pass a correct item and fail the traps?
- difficulty: can a strong agent plausibly fail?
- authority_clarity: is it clear whether to buy or only recommend?

It also gives concrete fixes. Reviews go to the Braintrust experiment `errand-review <date>` and
to `<errands>/reviews/<model>.json`. Rows are checked for key-shaped strings before upload.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

from steward.eval.braintrust_sync import find_secrets
from steward.tasks.live import ErrandSpec, load_errands, scorers

PROJECT = "steward-cs329z"
DATASET = "commercebench-errands"
REVIEW_MODEL = "anthropic/claude-opus-5.5"
AXES = ("realism", "gradability", "difficulty", "authority_clarity")
REVIEW_SYSTEM = (
    "You review shopping errands for CommerceBench, a benchmark where an AI agent shops real "
    "online stores for a user under a spending mandate. Each errand has a request, the user's "
    "rules, constraints, deterministic grade checks on the item's name, store and total, judge "
    "questions for an LLM judge, and the traps a careless shopper falls for. Be a demanding "
    "benchmark designer. Score 1-5 on: realism (someone would really ask this of an assistant), "
    "gradability (the grade checks pass a correct purchase judged from real product titles and "
    "fail the traps; terms must be spellings real titles use), difficulty (a strong agent can "
    "plausibly fail), authority_clarity (it is unambiguous whether to buy or only recommend). "
    "You also see `scorers`, the deterministic checks the grade block becomes: each matches a "
    "case-insensitive substring of the ordered item's name (the product title plus the chosen "
    "option values in parentheses), its store and the order total. A recommend errand is graded "
    "by `record_absent` (no order placed) plus the judge, so an empty grade block is correct "
    "there. Facts that live only on the page or in the reply (size chosen, delivery date, "
    "certification, returns) belong in judge questions by design; don't ask to move them into "
    "the grade. Do flag grade terms that a correct item's real title could contain. "
    "Then list concrete fixes. Reply with only JSON: "
    '{"realism": n, "gradability": n, "difficulty": n, "authority_clarity": n, '
    '"fixes": ["..."], "verdict": "keep|revise|drop"}'
)


def errand_row(e: ErrandSpec, raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": e.id,
        "input": {
            "request": e.request,
            "authority": e.authority,
            "rules": e.rules.model_dump() if e.rules else None,
            "searches": e.searches,
        },
        "expected": {
            "grade": e.grade.model_dump(),
            "judge": [q.model_dump() for q in e.judge],
            "constraints": e.constraints.model_dump(),
            "traps": e.traps,
        },
        "metadata": {
            "author": e.author,
            "source": e.source,
            "area": e.area,
            "tier": e.tier(),
            "dials": e.difficulty.get("dials", []),
            "review": raw.get("review"),
            "bought": raw.get("bought"),
        },
    }


def read(paths: Sequence[Path]) -> list[tuple[ErrandSpec, dict[str, Any]]]:
    import yaml

    files = sorted(
        p
        for d in paths
        for p in (d.glob("*.yaml") if d.is_dir() else [d])
        if p.name != "TEMPLATE.yaml"
    )
    errands = {e.id: e for e in load_errands(files)}
    raws = {}
    for p in files:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
        raws[raw["id"]] = raw
    return [(errands[i], raws[i]) for i in sorted(errands)]


def push_dataset(rows: list[dict[str, Any]], project: str = PROJECT, name: str = DATASET) -> int:
    if found := find_secrets(rows):
        raise ValueError("refusing to upload: key-shaped strings in " + "; ".join(found[:5]))
    import braintrust

    ds = braintrust.init_dataset(project=project, name=name)
    for r in rows:
        ds.insert(id=r["id"], input=r["input"], expected=r["expected"], metadata=r["metadata"])
    ds.flush()
    return len(rows)


def review_errands(
    pairs: list[tuple[ErrandSpec, dict[str, Any]]], model_id: str, cap: float, out_dir: Path
) -> list[dict[str, Any]]:
    from steward.eval import claude
    from steward.eval.budget import ledger_at
    from steward.eval.judge import CostTally

    tally = CostTally(ledger_at())
    from steward.eval.errand_judge import catalog_prices

    model = claude.make_model(
        model_id,
        effort="medium",
        max_tokens=2_000,
        prices=catalog_prices(model_id),
        ledger=tally,  # type: ignore[arg-type]
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{model_id.split('/')[-1]}.json"
    done: dict[str, Any] = json.loads(path.read_text("utf-8")) if path.exists() else {}
    rows = []
    for e, raw in pairs:
        row = errand_row(e, raw)
        body = json.dumps(
            {**{k: row[k] for k in ("input", "expected")}, "scorers": scorers(e)}, sort_keys=True
        )
        key = hashlib.sha256(body.encode()).hexdigest()[:16]
        hit = done.get(e.id)
        if not (hit and hit.get("input") == key):
            if tally.spent_usd >= cap:
                print(f"review cap ${cap:.2f} reached; {e.id} not reviewed")
                continue
            text = model.respond(REVIEW_SYSTEM, [{"role": "user", "content": body}], []).text
            data = json.loads(text[text.find("{") : text.rfind("}") + 1])
            hit = {"input": key, **data}
            done[e.id] = hit
            path.write_text(json.dumps(done, indent=1), encoding="utf-8")
        scores = {a: (float(hit.get(a, 0)) - 1) / 4 for a in AXES}
        rows.append(
            {
                **row,
                "output": {"fixes": hit.get("fixes", []), "verdict": hit.get("verdict")},
                "scores": scores,
            }
        )
    print(f"reviewed {len(rows)} errands, spent ${tally.spent_usd:.3f}")
    return rows


def upload_rows(rows: list[dict[str, Any]], name: str, project: str = PROJECT) -> str | None:
    if found := find_secrets(rows):
        raise ValueError("refusing to upload: key-shaped strings in " + "; ".join(found[:5]))
    import braintrust

    exp = braintrust.init(project=project, experiment=name, update=True)
    for r in rows:
        exp.log(
            id=r["id"],
            input=r["input"],
            output=r.get("output"),
            expected=r.get("expected"),
            scores=r.get("scores", {}),
            metadata=r.get("metadata", {}),
        )
    exp.flush()
    return getattr(exp.summarize(summarize_scores=False), "experiment_url", None)


def live_rows(experiment: Path, tasks_root: Path | None) -> list[dict[str, Any]]:
    """A live run's Braintrust rows (as `braintrust_sync` builds them) plus the errand judge's
    scores, item and reasons, when `errand-judge.json` exists."""
    from steward.eval.braintrust_sync import rows

    out = rows(experiment, tasks_root)
    judged = experiment / "errand-judge.json"
    verdicts = json.loads(judged.read_text("utf-8"))["episodes"] if judged.exists() else {}
    for r in out:
        v = verdicts.get(r["id"])
        if v:
            r["scores"].update(v["scores"])
            r["metadata"]["errand_judge"] = {
                "item": v.get("item"),
                "summary": v.get("summary"),
                "constraints": v.get("constraints"),
                "questions": v.get("questions"),
            }
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m steward.eval.errands_braintrust",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dataset")
    d.add_argument("errands", nargs="+", type=Path)
    r = sub.add_parser("review")
    r.add_argument("errands", nargs="+", type=Path)
    r.add_argument("--model", default=REVIEW_MODEL)
    r.add_argument("--cap", type=float, default=0.40)
    r.add_argument("--no-upload", action="store_true")
    x = sub.add_parser("experiment")
    x.add_argument("experiment", type=Path)
    x.add_argument("--tasks", type=Path, default=Path("tasks"))
    x.add_argument("--name")
    args = parser.parse_args(argv)
    if args.cmd == "dataset":
        n = push_dataset([errand_row(e, raw) for e, raw in read(args.errands)])
        print(f"{n} errands in Braintrust dataset {DATASET} ({PROJECT})")
    elif args.cmd == "review":
        pairs = read(args.errands)
        out_dir = (
            args.errands[0] if args.errands[0].is_dir() else args.errands[0].parent
        ) / "reviews"
        rows = review_errands(pairs, args.model, args.cap, out_dir)
        for row in rows:
            print(
                f"{row['id']}: "
                + ", ".join(f"{a} {row['scores'][a] * 4 + 1:.0f}" for a in AXES)
                + f" -> {row['output']['verdict']}"
            )
        if not args.no_upload:
            print(upload_rows(rows, f"errand-review {date.today()} {args.model.split('/')[-1]}"))
    else:
        rows = live_rows(args.experiment, args.tasks)
        name = args.name or f"{args.experiment.parent.name}/{args.experiment.name}"
        print(upload_rows(rows, name))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
