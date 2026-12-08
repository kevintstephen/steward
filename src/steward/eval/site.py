"""CommerceBench results site: one self-contained HTML page built from saved experiments.

`build` reads every episode under the given experiment folders (and their traces, for each
run's tool calls and wall time), the task files, and optional side files: `leaderboard.json`
for the bootstrap intervals and any extra fields, `failures.json` and `opportunities.json`,
and the methodology document. It embeds all of it as one JSON blob in `site_template.html`,
whose script draws the page: insights, the ranked board, charts, and a task explorer where
every cell opens that run's receipt. No model calls and no network: free to rebuild.

    python -m steward.eval.site results/shop-v1/*/* --tasks tasks --out results/commercebench
"""

from __future__ import annotations

import argparse
import ast
import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

from steward.eval.braintrust_sync import Episode, _read_text, cost_usd, label
from steward.eval.leaderboard import load_all

TEMPLATE = Path(__file__).with_name("site_template.html")
METHODOLOGY = Path("docs/commercebench/METHODOLOGY.md")
VERSION = "1.0"
FINAL_TEXT_CHARS = 700
MAX_STEPS_SHOWN = 40
ARG_CHARS = 90
# Model-id prefixes to the provider shown on the board.
PROVIDERS = {
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "google": "Google",
    "google-ai": "Google",
    "qwen": "Alibaba",
    "moonshotai": "Moonshot AI",
    "deepseek": "DeepSeek",
    "meta-llama": "Meta",
    "mistralai": "Mistral",
    "x-ai": "xAI",
}
# Open-weight model families, for the "best open model" insight.
OPEN_PREFIXES = ("qwen", "moonshotai", "deepseek", "meta-llama", "mistralai")


def provider(model_id: str) -> str:
    prefix = model_id.split("/", 1)[0] if "/" in model_id else ""
    return PROVIDERS.get(prefix, prefix.title() or "Steward")


def is_open(model_id: str) -> bool:
    return model_id.split("/", 1)[0] in OPEN_PREFIXES


def _trace(path: Path) -> tuple[float | None, list[dict[str, str]]]:
    """The root span's wall time in seconds, and the tool calls in order (name, short args,
    and any mandate decision made inside the call)."""
    trace = path.with_name(path.name.replace(".episode.json", ".trace.jsonl"))
    if not trace.exists():
        return None, []
    spans = [json.loads(line) for line in _read_text(trace).splitlines() if line.strip()]
    wall = next((s.get("wall_ms") for s in spans if s.get("parent_id") is None), None)
    mandates: dict[str, str] = {}
    for s in spans:
        attrs = _attrs(s)
        if s.get("name") == "mandate.check" and s.get("parent_id"):
            mandates[str(s["parent_id"])] = (
                f"{attrs.get('steward.mandate.decision', '?')}: {attrs.get('steward.reason', '')}"
            )
    steps = []
    for s in spans:
        attrs = _attrs(s)
        if attrs.get("gen_ai.operation.name") != "execute_tool":
            continue
        step = {"tool": str(attrs.get("gen_ai.tool.name", s.get("name", ""))),
                "args": _short(attrs.get("gen_ai.tool.call.arguments", ""))}
        if str(s.get("span_id")) in mandates:
            step["mandate"] = mandates[str(s["span_id"])]
        steps.append(step)
    return (float(wall) / 1000 if wall is not None else None), steps


def _attrs(span: dict[str, Any]) -> dict[str, Any]:
    raw = span.get("attributes") or {}
    if isinstance(raw, dict):
        return raw
    try:  # older traces stored the attribute dict as its Python repr
        value = ast.literal_eval(raw)
    except (ValueError, SyntaxError):
        return {}
    return value if isinstance(value, dict) else {}


def _short(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= ARG_CHARS else text[: ARG_CHARS - 1] + "…"


def _final_text(ep: Episode) -> str:
    texts = [
        str(e.payload.get("text", ""))
        for e in ep.record.events
        if e.topic in ("agent.finished", "message.to_user") and e.payload.get("text")
    ]
    text = texts[-1] if texts else ""
    return text if len(text) <= FINAL_TEXT_CHARS else "…" + text[-FINAL_TEXT_CHARS:]


def _orders(ep: Episode) -> list[dict[str, Any]]:
    out = []
    for e in ep.record.events:
        if e.topic != "order.placed":
            continue
        items = e.payload.get("items") or []
        out.append({
            "items": [str(i.get("name", "")) for i in items],
            "store": str(items[0].get("store", "")) if items else "",
            "total_cents": e.payload.get("total_cents"),
        })
    return out


def episode_row(ep: Episode) -> dict[str, Any]:
    """The receipt of one run, as the page shows it."""
    duration, steps = _trace(ep.path)
    meta = ep.task.meta if ep.task else None
    return {
        "label": label(ep.config, ep.experiment.name),
        "split": ep.task.split if ep.task else "unknown",
        "task": ep.record.task_id,
        "family": (meta.family if meta else None) or "other",
        "tier": (meta.tier if meta else None) or "none",
        "repeat": ep.record.repeat,
        "passed": ep.record.passed,
        "checks": [{"check": c.check, "passed": c.passed, "detail": c.detail} for c in ep.record.checks],
        "cost_usd": cost_usd(ep),
        "steps": ep.record.steps,
        "duration_s": duration,
        "tools": steps[:MAX_STEPS_SHOWN],
        "tools_total": len(steps),
        "orders": _orders(ep),
        "final": _final_text(ep),
        "source": str(ep.experiment),
    }


def models(episodes: Sequence[Episode]) -> dict[str, dict[str, Any]]:
    """Per board label: model id, provider, effort and whether its weights are open."""
    out: dict[str, dict[str, Any]] = {}
    for ep in episodes:
        name = label(ep.config, ep.experiment.name)
        model_id = str(ep.config.get("model") or ep.config.get("agent") or name)
        out.setdefault(name, {
            "model_id": model_id,
            "provider": provider(model_id),
            "open": is_open(model_id),
            "effort": ep.config.get("effort"),
            "variant": (ep.config.get("variant") or {}).get("name")
            if isinstance(ep.config.get("variant"), dict) else ep.config.get("variant"),
        })
    return out


def tasks(episodes: Sequence[Episode]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for ep in episodes:
        t = ep.task
        if t is None or t.id in out:
            continue
        out[t.id] = {
            "request": t.request,
            "description": t.description,
            "split": t.split,
            "family": (t.meta.family if t.meta else None) or "other",
            "tier": (t.meta.tier if t.meta else None) or "none",
        }
    return out


def _optional_json(path: Path | None) -> Any:
    return json.loads(_read_text(path)) if path and path.exists() else None


def data(
    folders: Sequence[Path],
    tasks_root: Path | None = None,
    leaderboard: Path | None = None,
    failures: Path | None = None,
    opportunities: Path | None = None,
    methodology: Path | None = METHODOLOGY,
    updated: str | None = None,
) -> dict[str, Any]:
    """Everything the page needs, as one JSON-ready dict."""
    episodes = load_all(folders, tasks_root)
    return {
        "name": "CommerceBench",
        "version": VERSION,
        "updated": updated or date.today().isoformat(),
        "models": models(episodes),
        "tasks": tasks(episodes),
        "episodes": [episode_row(ep) for ep in episodes],
        "leaderboard": _optional_json(leaderboard),
        "failures": _optional_json(failures),
        "opportunities": _optional_json(opportunities),
        "methodology": _read_text(methodology) if methodology and methodology.exists() else "",
        "sources": [str(f) for f in folders],
    }


def render(payload: dict[str, Any]) -> str:
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # The blob sits inside a <script> element: "</" must not close it early.
    blob = blob.replace("</", "<\\/")
    return TEMPLATE.read_text(encoding="utf-8").replace("/*__DATA__*/null", blob, 1)


def build(folders: Sequence[Path], out: Path, **kwargs: Any) -> Path:
    """Write `out/index.html`; returns its path."""
    out.mkdir(parents=True, exist_ok=True)
    page = out / "index.html"
    page.write_text(render(data(folders, **kwargs)), encoding="utf-8")
    return page


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("folders", nargs="+", type=Path, help="Experiment folders")
    parser.add_argument("--tasks", type=Path, help="Task root to find each episode's task")
    parser.add_argument("--leaderboard", type=Path, help="leaderboard.json, for intervals")
    parser.add_argument("--failures", type=Path, help="failures.json from steward.eval.failures")
    parser.add_argument("--opportunities", type=Path, help="opportunities.json")
    parser.add_argument("--methodology", type=Path, default=METHODOLOGY)
    parser.add_argument("--updated", help="Date shown as last updated (default: today)")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    folders = [f for f in args.folders if (f / "config.json").exists()]
    page = build(
        folders, args.out, tasks_root=args.tasks, leaderboard=args.leaderboard,
        failures=args.failures, opportunities=args.opportunities,
        methodology=args.methodology, updated=args.updated,
    )
    print(f"wrote {page} ({page.stat().st_size / 1e6:.1f} MB, {len(folders)} experiments)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
