"""Small hand-written episodes for the eval-report tests: no agent, no model, no saved results."""

import json
from pathlib import Path

from steward.eval.metrics import EpisodeRecord
from steward.tasks.spec import TaskSpec, load_task

ROOT = Path(__file__).resolve().parents[1]
SHOP = ROOT / "tasks" / "dev" / "shop"


def task(task_id: str, **meta) -> TaskSpec:
    """A dev shop task from the repo, with `meta` fields overridden (e.g. family="A5")."""
    spec = load_task(SHOP / f"{task_id}.yaml")
    if meta:
        spec = spec.model_copy(update={"meta": spec.meta.model_copy(update=meta)})
    return spec


def order(order_id="cs-1", sku="o-x:default", cents=4000):
    return [
        (
            "payment.captured",
            {"amount_cents": cents, "authorization": "rule", "order_id": order_id},
        ),
        ("order.placed", {"order_id": order_id, "items": [{"sku": sku}], "total_cents": cents}),
    ]


def ask(text="Should I buy it?"):
    return [
        ("message.to_user", {"kind": "question", "text": text}),
        ("message.from_user", {"text": "I'm not sure, use your best judgment."}),
    ]


def record(spec: TaskSpec, failed=(), events=(), reply="Done.", repeat=0, steps=5, usage=None):
    """An episode of `spec` whose checks named in `failed` failed; the reply ends the log."""
    checks = [
        {"check": c.label(), "passed": c.label() not in failed, "detail": "synthetic"}
        for c in spec.scorer
    ]
    start = spec.environment.start_time
    log = [{"at": start, "topic": t, "source": "shop", "payload": p} for t, p in events]
    if reply is not None:
        log.append(
            {"at": start, "topic": "agent.finished", "source": "agent", "payload": {"text": reply}}
        )
    return EpisodeRecord.model_validate(
        {
            "task_id": spec.id,
            "repeat": repeat,
            "mode": None,
            "passed": not failed,
            "checks": checks,
            "start": start,
            "end": start + spec.stopping.horizon,
            "issues": [],
            "runs": 1,
            "steps": steps,
            "usage": usage or {"input_tokens": 100, "output_tokens": 50},
            "model": "",
            "best_total_cents": spec.meta.best_total_cents if spec.meta else None,
            "events": log,
        }
    )


def save(folder: Path, config: dict, records: list[EpisodeRecord], wall_ms=2000.0) -> Path:
    """Write an experiment folder as `steward.eval.experiment` lays it out, with tiny traces."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.json").write_text(json.dumps(config))
    for r in records:
        d = folder / r.task_id
        d.mkdir(exist_ok=True)
        data = json.loads(r.model_dump_json())
        data["task_path"] = str(SHOP / f"{r.task_id}.yaml")
        (d / f"r{r.repeat}.episode.json").write_text(json.dumps(data))
        span = {
            "span_id": 1,
            "parent_id": None,
            "wall_ms": wall_ms,
            "status": "ok",
            "attributes": {"steward.stop": "done", "steward.steps": r.steps},
        }
        (d / f"r{r.repeat}.trace.jsonl").write_text(json.dumps(span) + "\n")
    return folder
