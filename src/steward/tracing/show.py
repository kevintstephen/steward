"""Print a trace file as a readable span tree, for demos and debugging.

    uv run python -m steward.tracing.show runs/<time>/<task-id>.trace.jsonl
    uv run python -m steward.tracing.show runs/<time>/<task-id>.trace.jsonl --full

One line per span, nested as the spans were, each with its simulated time: agent runs (numbered
when a proactive episode has several), model calls (tokens and what the model said), tool calls
(arguments and result), mandate decisions, approvals, LLM filter decisions, monitor triggers
(what set them off and what they found) and monitor errors. Long values are cut to fit the line unless --full is given.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from steward.tracing.tracer import Span

WIDTH = 120  # characters per line before long values are cut


def load(path: str | Path) -> list[Span]:
    with open(path) as f:
        return [Span.model_validate_json(line) for line in f if line.strip()]


def render(spans: list[Span], width: int | None = WIDTH) -> str:
    """The span tree as text; `width=None` keeps every value whole."""
    children: dict[int | None, list[Span]] = {}
    for s in sorted(spans, key=lambda s: s.span_id):
        children.setdefault(s.parent_id, []).append(s)
    lines: list[str] = []
    runs = [s.span_id for s in children.get(None, []) if _op(s) == "invoke_agent"]

    def walk(parent: int | None, indent: str) -> None:
        kids = children.get(parent, [])
        for i, span in enumerate(kids):
            last = i == len(kids) - 1
            branch = "" if parent is None else ("└─ " if last else "├─ ")
            run = runs.index(span.span_id) + 1 if len(runs) > 1 and span.span_id in runs else None
            line = f"{_time(span.sim_start)}  {indent}{branch}{describe(span, run)}"
            lines.append(line if width is None else _cut(line, width))
            walk(span.span_id, indent + ("" if parent is None else ("   " if last else "│  ")))

    walk(None, "")
    return "\n".join(lines)


def describe(span: Span, run: int | None = None) -> str:
    """One line for a span: what happened, without its time or tree prefix. `run` numbers an
    agent run among several."""
    a = span.attributes
    op = _op(span)
    error = " ✗" if span.status == "error" else ""
    if op == "invoke_agent":
        stop, steps = a.get("steward.stop", "?"), a.get("steward.steps", "?")
        name = a.get("gen_ai.agent.name", "") + (f", run {run}" if run else "")
        plural = "" if steps == 1 else "s"
        return f"agent {name}: {stop} after {steps} step{plural}{error}"
    if op == "chat":
        tokens = (
            f" ({a['gen_ai.usage.input_tokens']} in, {a['gen_ai.usage.output_tokens']} out)"
            if "gen_ai.usage.input_tokens" in a
            else ""
        )
        said = _said(a.get("steward.output"))
        return f"model {a.get('gen_ai.request.model', '')}{tokens}{error}" + (
            f': "{said}"' if said else ""
        )
    if op == "execute_tool":
        args = _compact(a.get("gen_ai.tool.call.arguments", {}))
        result = _compact(a.get("gen_ai.tool.call.result", ""))
        mark = " ✗" if a.get("steward.is_error") else error
        return f"tool {a.get('gen_ai.tool.name', '')}({args}){mark} → {result}"
    if span.name == "mandate.check":
        amount = a.get("steward.amount_cents")
        dollars = f" ${amount / 100:,.2f}" if isinstance(amount, int) else ""
        merchant = a.get("steward.merchant", "")
        decision, reason = a.get("steward.mandate.decision", "?"), a.get("steward.reason", "")
        return f"mandate {decision}: {merchant}{dollars}" + (f" ({reason})" if reason else "")
    if span.name == "approval.request":
        return "user " + ("approved" if a.get("steward.approved") else "declined")
    if span.name.startswith("monitor.trigger"):
        on = f" (on {a['steward.monitor.event']})" if "steward.monitor.event" in a else ""
        text = f": {_compact(a['steward.monitor.text'])}" if "steward.monitor.text" in a else ""
        rule, action = a.get("steward.monitor.rule", ""), a.get("steward.monitor.action", "")
        return f"monitor {rule} → {action}{on}{text}"
    if span.name.startswith("monitor.filter"):
        rule = a.get("steward.monitor.rule", "")
        suggested = a.get("steward.monitor.rule_action", "")
        if "steward.monitor.action" not in a:
            return f"filter {rule}: kept {suggested}"
        reason = a.get("steward.monitor.reason", "")
        return f"filter {rule}: {suggested} → {a['steward.monitor.action']}: {_compact(reason)}"
    if span.name.startswith("monitor.error"):
        where = a.get("steward.monitor.where", span.name.removeprefix("monitor.error").strip())
        return (
            f"monitor error in {where} ✗: {a.get('error.type', '?')}: {a.get('error.message', '')}"
        )
    extra = ", ".join(f"{k}={_compact(v)}" for k, v in a.items())
    return f"{span.name}{error}" + (f" [{extra}]" if extra else "")


def _op(span: Span) -> Any:
    return span.attributes.get("gen_ai.operation.name")


def _time(t: datetime | None) -> str:
    return t.strftime("%m-%d %H:%M:%S") if t else " " * 14


def _said(output: Any) -> str:
    # The model's visible text; thinking blocks and tool calls are shown elsewhere or not at all.
    if not isinstance(output, list):
        return ""
    texts = [b.get("text", "") for b in output if isinstance(b, dict) and b.get("type") == "text"]
    return " ".join(" ".join(texts).split())


def _compact(value: Any) -> str:
    if isinstance(value, str):
        return " ".join(value.split())
    return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))


def _cut(line: str, width: int) -> str:
    return line if len(line) <= width else line[: width - 1] + "…"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", type=Path, help="A *.trace.jsonl file written by steward-run")
    parser.add_argument("--full", action="store_true", help="Do not cut long values")
    args = parser.parse_args(argv)
    spans = load(args.path)
    print(f"{args.path.name}: {len(spans)} spans\n")
    print(render(spans, width=None if args.full else WIDTH))


if __name__ == "__main__":
    main()
