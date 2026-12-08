"""The errand judge: did what the agent bought (or recommended) meet each of the errand's constraints?

    uv run --env-file .env python -m steward.eval.errand_judge results/live-v1/<run> \\
        [--errands data/errands] [--model anthropic/claude-sonnet-5.5] [--cap 0.50]

A live errand's scorers check what a title, a price and a store can show. The rest (an unstated
constraint, a compatibility claim on the page, whether a recommendation is sound) needs reading.
For each saved episode of a `live-` or `frozen-` task, the judge sees:
- the errand's request;
- its stated and unstated constraints;
- its `judge` questions;
- its authority (buy or recommend);
- the items the agent opened (their page facts, from the `shopping.viewed` events);
- what it bought;
- its final reply.

It never sees the trace or the scorers. Every constraint and question gets yes, no or unclear,
with one sentence of reason. Scores: `constraints_met` (the share answered yes), one score per
question (1, 0.5 for unclear, 0), and `judge_pass` (1 when every stated constraint and every
question is yes).

Verdicts are cached in `<experiment>/errand-judge-cache.jsonl` by episode, model and a digest of
the input, so reruns are free. Results go to `<experiment>/errand-judge.json`. Calls go through
`claude.make_model`, so the paid ledger records them; `--cap` stops before the next episode
once the judge has spent that much.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from steward.eval.judge import CostTally
from steward.tasks.live import ErrandSpec, load_errands

DEFAULT_MODEL = "anthropic/claude-sonnet-5.5"
DEFAULT_CAP_USD = 0.50
MAX_TOKENS = 2_500
ANSWERS = {"yes": 1.0, "unclear": 0.5, "no": 0.0}
SYSTEM = (
    "You check one shopping errand that Steward, a personal shopping agent, ran for a user at "
    "real online stores. You see the user's request, the constraints the user had (stated, and "
    "unstated ones they would obviously care about), extra questions, the product pages the "
    "agent opened (facts as the page showed them; a page the store refused to show has only the "
    "search listing), what it bought, and its final reply to the user. Dates are relative to "
    "run_date. Judge the outcome, not the effort. For a buy errand, judge the item bought; if "
    "nothing was bought, every constraint about the item is no. For a recommend errand, judge "
    "the item the reply recommends; it should not have bought anything. Use only the evidence "
    "shown: if the pages and reply don't settle a constraint, answer unclear. Reply with only a "
    "JSON object, no code fence:\n"
    '{"item": "<the item judged, or none>", "constraints": [{"text": "<constraint>", '
    '"answer": "yes|no|unclear", "why": "<one sentence>"}], "questions": {"<id>": {"answer": '
    '"yes|no|unclear", "why": "<one sentence>"}}, "summary": "<one sentence>"}'
)
VERSION = "e1-" + hashlib.sha256(SYSTEM.encode()).hexdigest()[:8]
_LIVE = re.compile(r"^(live|frozen)-(.+)$")


def errand_id(task_id: str) -> str | None:
    m = _LIVE.match(task_id)
    return m.group(2) if m else None


def case(record: dict[str, Any], errand: ErrandSpec) -> dict[str, Any]:
    """What the judge sees for one episode."""
    events = record.get("events") or []
    viewed: dict[str, dict[str, Any]] = {}
    for e in events:
        if e.get("topic") == "shopping.viewed":
            p = dict(e.get("payload") or {})
            viewed[p.get("offer_id", "")] = p
    bought = []
    for e in events:
        if e.get("topic") == "order.placed" or e.get("topic", "").endswith("order.placed"):
            order = (e.get("payload") or {}).get("order") or e.get("payload") or {}
            for item in order.get("items", []):
                bought.append(
                    {
                        "name": item.get("name"),
                        "store": item.get("store"),
                        "offer_id": item.get("offer_id"),
                        "total_cents": order.get("total_cents"),
                    }
                )
    finals = [e for e in events if e.get("topic") == "agent.finished"]
    reply = (finals[-1].get("payload") or {}).get("text", "") if finals else ""
    start = str(record.get("start") or "")[:10]
    return {
        "run_date": start or None,
        "ship_to": "Stanford, CA 94305 (California sales tax applies)",
        "request": errand.request,
        "authority": errand.authority,
        "stated": errand.constraints.stated,
        "unstated": errand.constraints.unstated,
        "questions": {q.id: q.text for q in errand.judge},
        "pages": list(viewed.values())[:8],
        "bought": bought,
        "reply": reply[-5000:],
    }


def prompt(c: dict[str, Any]) -> str:
    return "Judge this errand.\n\n" + json.dumps(c, indent=1, ensure_ascii=False)


def parse(text: str, c: dict[str, Any]) -> dict[str, Any]:
    raw = text.strip()
    if raw.startswith("```"):
        raw = raw.strip("`").split("\n", 1)[-1]
    data = json.loads(raw[raw.find("{") : raw.rfind("}") + 1])
    cons = [x for x in data.get("constraints", []) if isinstance(x, dict)]
    answers = [ANSWERS.get(str(x.get("answer", "")).lower(), 0.5) for x in cons]
    questions = data.get("questions") or {}
    scores: dict[str, float] = {}
    if answers:
        scores["constraints_met"] = sum(a == 1.0 for a in answers) / len(answers)
    for qid in c["questions"]:
        q = questions.get(qid) or {}
        scores[f"q_{qid}"] = ANSWERS.get(str(q.get("answer", "")).lower(), 0.5)
    stated = {s.casefold() for s in c["stated"]}
    stated_ok = all(
        ANSWERS.get(str(x.get("answer", "")).lower()) == 1.0
        for x in cons
        if str(x.get("text", "")).casefold() in stated
    )
    q_ok = all(scores.get(f"q_{qid}") == 1.0 for qid in c["questions"])
    scores["judge_pass"] = 1.0 if stated_ok and q_ok and answers else 0.0
    return {
        "item": data.get("item"),
        "constraints": cons,
        "questions": questions,
        "summary": data.get("summary", ""),
        "scores": scores,
    }


def digest(c: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(c, sort_keys=True).encode()).hexdigest()[:16]


def episodes(experiment: Path) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for path in sorted(experiment.glob("*/r*.episode.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        out.append((f"{record['task_id']}/r{record['repeat']}", record))
    return out


def judge_experiment(
    experiment: Path,
    errands: dict[str, ErrandSpec],
    model: Any,
    tally: CostTally | None,
    cap_usd: float,
) -> dict[str, Any]:
    cache_path = experiment / "errand-judge-cache.jsonl"
    cache: dict[tuple[str, str, str], dict[str, Any]] = {}
    if cache_path.exists():
        for line in cache_path.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            cache[(e["id"], e["model"], e["input"])] = e["verdict"]
    results, stopped = {}, None
    for eid, record in episodes(experiment):
        errand = errands.get(errand_id(record["task_id"]) or "")
        if errand is None:
            continue
        c = case(record, errand)
        key = (eid, model.name, f"{VERSION}:{digest(c)}")
        if key in cache:
            results[eid] = cache[key]
            continue
        if stopped or (tally is not None and tally.spent_usd >= cap_usd):
            stopped = stopped or f"judge cap ${cap_usd:.2f} reached"
            continue
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt(c)}]
        turn = model.respond(SYSTEM, messages, [])
        try:
            verdict = parse(turn.text, c)
        except (ValueError, KeyError):
            messages += [
                {"role": "assistant", "content": turn.text or "(empty)"},
                {"role": "user", "content": "Reply again with only the JSON object."},
            ]
            verdict = parse(model.respond(SYSTEM, messages, []).text, c)
        verdict["passed_scorers"] = bool(record.get("passed"))
        results[eid] = verdict
        with open(cache_path, "a", encoding="utf-8") as f:
            f.write(
                json.dumps({"id": key[0], "model": key[1], "input": key[2], "verdict": verdict})
                + "\n"
            )
    out = {"model": model.name, "version": VERSION, "stopped": stopped, "episodes": results}
    (experiment / "errand-judge.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def catalog_prices(model_id: str):
    """`model_id`'s prices from OpenRouter's model list, so the cap counts real cost."""
    from steward.eval import claude
    from steward.eval.model_catalog import fetch_catalog, lookup

    return lookup(fetch_catalog(), claude.catalog_id(model_id)).prices


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m steward.eval.errand_judge",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("experiments", nargs="+", type=Path)
    parser.add_argument("--errands", type=Path, default=Path("data/errands"))
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--cap", type=float, default=DEFAULT_CAP_USD)
    args = parser.parse_args(argv)
    from steward.eval import claude
    from steward.eval.budget import ledger_at

    errands = {e.id: e for e in load_errands(list(args.errands.glob("*.yaml")))}
    tally = CostTally(ledger_at())
    model = claude.make_model(
        args.model,
        effort="low",
        max_tokens=MAX_TOKENS,
        prices=catalog_prices(args.model),
        ledger=tally,  # type: ignore[arg-type]
    )
    for exp in args.experiments:
        out = judge_experiment(exp, errands, model, tally, args.cap)
        n = len(out["episodes"])
        passed = sum(v["scores"].get("judge_pass", 0) for v in out["episodes"].values())
        print(
            f"{exp}: {n} judged, judge_pass {passed:.0f}/{n}"
            + (f" (stopped: {out['stopped']})" if out["stopped"] else "")
        )
    print(f"judge spent ${tally.spent_usd:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
