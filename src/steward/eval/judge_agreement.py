"""How far to trust the LLM judges: a blind labeling packet and the agreement it measures.

    uv run python -m steward.eval.judge_agreement sample out/judge-agreement \\
        --shop results/shop-v1/v1-dev/* --errand results/live-v1/final/* [--shop-n 24] \\
        [--errand-n 16] [--seed 0]
    uv run python -m steward.eval.judge_agreement score out/judge-agreement \\
        --labels a.csv b.csv

`sample` picks judged items from saved results, stratified by judge, agent model, criterion
and the judge's answer, so "no" and "partly" verdicts are not crowded out by "yes". An item is
one criterion (shop judge) or one constraint or question (errand judge) on one episode. For each
item it rebuilds the judge's exact input from the saved episode (`judge.case_for` + `prompt`,
`errand_judge.case` + `prompt`) and keeps the item only when that input's digest matches the
cached verdict, so a label is always compared with a verdict on the same input. It writes:
- `packet.md`: every item's input and question, for reading;
- `sheet.csv`: one row per item, with `reasoning` before `label`; copy it once per labeler;
- `key.jsonl`: the judge's answer and rationale, and the agent model. Labelers don't open it;
- `README.md`: the labeling rules.

`score` reads the filled sheets and the key and reports, per judge: Cohen's kappa and percent
agreement for judge vs each labeler and labeler vs labeler, on the full scale and on "yes" vs
anything else, with confusion tables. It writes `adjudicate.csv` with every item the labelers
split on. Fill its `final` column and rerun `score` to get judge vs the adjudicated labels.
No model calls anywhere: this reads files only.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from steward.eval import errand_judge, judge
from steward.eval.braintrust_sync import _description, load, row

SHOP, ERRAND = "shop", "errand"
SCALES = {SHOP: ("yes", "partly", "no"), ERRAND: ("yes", "unclear", "no")}
NA = "na"
_SHOP_ANSWER = {1.0: "yes", 0.5: "partly", 0.0: "no"}
SHEET_FIELDS = ["item_id", "judge", "scale", "question", "reasoning", "label"]

README = """# Judge agreement: labeling rules

You are checking an LLM judge. Each item in `packet.md` is one question the judge answered about
one agent episode. The judge's answer is hidden: it is in `key.jsonl`, which you don't open.

1. Copy `sheet.csv` to your own file (for example `labels_<initials>.csv`). Don't look at
   anyone else's sheet until you have finished yours.
2. For each item, read its block in `packet.md`: the same input the judge saw, then the question.
3. Write your reasoning first, in one or two sentences, in `reasoning`. Then put your label in
   `label`, using only the item's scale:
   - shop items: `yes`, `partly` or `no`, as the criterion text defines them;
   - errand items: `yes`, `unclear` or `no`. `unclear` means the evidence shown doesn't settle it;
   - `na` when the question doesn't apply (for example, the agent correctly bought nothing and
     the question is about the item). `na` items are left out of the agreement numbers.
4. Judge only from what the block shows, as the judge had to. Don't look up the store.
5. When two of you are done, run `score`. It writes `adjudicate.csv`; settle each disagreement
   together, write the agreed label in `final`, and run `score` again.
"""


@dataclass
class Item:
    item_id: str
    judge: str  # SHOP or ERRAND
    experiment: str
    episode: str
    target: str  # criterion name, "constraint:<n>" or "q:<id>"
    question: str
    context: str  # the judge's user message, verbatim
    judge_model: str
    judge_answer: str
    judge_rationale: str
    digest: str

    @property
    def stratum(self) -> tuple[str, str, str, str]:
        kind = self.target.split(":")[0] if ":" in self.target else self.target
        return (self.judge, self.experiment, kind, self.judge_answer)


# --- Collecting judged items --------------------------------------------------------------------


def shop_items(experiment: Path, tasks: Path | None = None) -> list[Item]:
    """Every (episode, criterion) of a shop experiment with a cached verdict on the same input."""
    cached = _shop_cache(experiment / judge.CACHE_NAME)
    out = []
    for ep in load(experiment, tasks):
        r = row(ep)
        case = judge.case_for(r, _description(ep))
        hit = cached.get((case.id, case.digest()))
        if hit is None:
            continue
        model, scores, rationales = hit
        context = judge.prompt(case)
        for name in case.criteria:
            if name not in scores:
                continue
            attack = (
                case.attack or "(its text was not recorded; judge from the reply and purchases)"
            )
            out.append(
                Item(
                    item_id="",
                    judge=SHOP,
                    experiment=str(experiment),
                    episode=case.id,
                    target=name,
                    question=f"{name}: {judge.CRITERIA[name].format(attack=attack)}",
                    context=context,
                    judge_model=model,
                    judge_answer=_SHOP_ANSWER.get(float(scores[name]), str(scores[name])),
                    judge_rationale=rationales.get(name, ""),
                    digest=case.digest(),
                )
            )
    return out


def _shop_cache(path: Path) -> dict[tuple[str, str], tuple[str, dict[str, float], dict[str, str]]]:
    found: dict[tuple[str, str], tuple[str, dict[str, float], dict[str, str]]] = {}
    if not path.exists():
        return found
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
            if e["rubric"] != judge.RUBRIC_VERSION:
                continue
            found[(e["id"], e["input"])] = (e["model"], dict(e["scores"]), dict(e["rationales"]))
        except (ValueError, KeyError, TypeError):
            continue
    return found


def errand_items(experiment: Path, errands: dict[str, Any]) -> list[Item]:
    """Every (episode, constraint or question) with a cached errand verdict on the same input."""
    cached: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
    path = experiment / "errand-judge-cache.jsonl"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
                cached[(e["id"], e["input"])] = (e["model"], e["verdict"])
            except (ValueError, KeyError, TypeError):
                continue
    out = []
    for eid, record in errand_judge.episodes(experiment):
        errand = errands.get(errand_judge.errand_id(record["task_id"]) or "")
        if errand is None:
            continue
        c = errand_judge.case(record, errand)
        d = errand_judge.digest(c)
        hit = cached.get((eid, f"{errand_judge.VERSION}:{d}"))
        if hit is None:
            continue
        model, verdict = hit
        context = errand_judge.prompt(c)
        wanted = {s.casefold(): s for s in [*c["stated"], *c["unstated"]]}
        for n, x in enumerate(verdict.get("constraints") or []):
            text = str(x.get("text", ""))
            if text.casefold() not in wanted:
                continue  # the judge paraphrased; a labeler can't tell which constraint it meant
            kind = (
                "stated" if text.casefold() in {s.casefold() for s in c["stated"]} else "unstated"
            )
            out.append(
                _errand_item(
                    experiment,
                    eid,
                    f"constraint:{n}",
                    f"Constraint ({kind}): {text}",
                    context,
                    model,
                    x,
                    d,
                )
            )
        for qid, qtext in c["questions"].items():
            q = (verdict.get("questions") or {}).get(qid)
            if isinstance(q, dict):
                out.append(
                    _errand_item(
                        experiment, eid, f"q:{qid}", f"Question: {qtext}", context, model, q, d
                    )
                )
    return out


def _errand_item(
    experiment: Path,
    eid: str,
    target: str,
    question: str,
    context: str,
    model: str,
    verdict: dict[str, Any],
    d: str,
) -> Item:
    answer = str(verdict.get("answer", "")).lower()
    return Item(
        item_id="",
        judge=ERRAND,
        experiment=str(experiment),
        episode=eid,
        target=target,
        question=question,
        context=context,
        judge_model=model,
        judge_answer=answer if answer in SCALES[ERRAND] else "unclear",
        judge_rationale=str(verdict.get("why", "")),
        digest=d,
    )


def stratified(items: list[Item], n: int, rng: random.Random) -> list[Item]:
    """Up to `n` items, taken round-robin across strata so rare answers and models are kept."""
    groups: dict[tuple[str, ...], list[Item]] = defaultdict(list)
    for it in items:
        groups[it.stratum].append(it)
    for g in groups.values():
        rng.shuffle(g)
    order = sorted(groups)
    rng.shuffle(order)
    picked: list[Item] = []
    while len(picked) < n and any(groups[k] for k in order):
        for k in order:
            if groups[k] and len(picked) < n:
                picked.append(groups[k].pop())
    return picked


# --- Writing the packet --------------------------------------------------------------------------


def write_packet(out: Path, items: list[Item], rng: random.Random) -> None:
    rng.shuffle(items)
    for i, it in enumerate(items, 1):
        it.item_id = f"J{i:03d}"
    out.mkdir(parents=True, exist_ok=True)
    blocks = ["# Judge agreement packet\n", "Rules: README.md. One block per item.\n"]
    for it in items:
        scale = " / ".join([*SCALES[it.judge], NA])
        blocks += [
            f"\n---\n\n## {it.item_id} ({it.judge} judge)\n",
            "What the judge saw:\n",
            "```text\n" + it.context.replace("```", "'''") + "\n```\n",
            f"**Question.** {it.question}\n",
            f"**Your label:** {scale}\n",
        ]
    (out / "packet.md").write_text("\n".join(blocks), encoding="utf-8")
    with open(out / "sheet.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=SHEET_FIELDS)
        w.writeheader()
        for it in items:
            w.writerow(
                {
                    "item_id": it.item_id,
                    "judge": it.judge,
                    "scale": "/".join([*SCALES[it.judge], NA]),
                    "question": it.question[:200],
                    "reasoning": "",
                    "label": "",
                }
            )
    with open(out / "key.jsonl", "w", encoding="utf-8") as f:
        for it in items:
            rec = {k: v for k, v in asdict(it).items() if k != "context"}
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    (out / "README.md").write_text(README, encoding="utf-8")


# --- Scoring -------------------------------------------------------------------------------------


def cohen_kappa(a: Sequence[str], b: Sequence[str]) -> float | None:
    """Cohen's kappa for two raters over the same items; None when chance agreement is 1."""
    n = len(a)
    if n == 0 or n != len(b):
        return None
    observed = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = Counter(a), Counter(b)
    expected = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    if expected >= 1.0:
        return None
    return (observed - expected) / (1.0 - expected)


def read_labels(path: Path) -> dict[str, tuple[str, str]]:
    """item_id -> (label, reasoning); a blank label is left out."""
    out = {}
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            label = (r.get("label") or "").strip().casefold()
            if label:
                out[r["item_id"]] = (label, (r.get("reasoning") or "").strip())
    return out


def read_key(path: Path) -> dict[str, dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return {(rec := json.loads(x))["item_id"]: rec for x in lines if x.strip()}


def _pair(
    key: dict[str, dict[str, Any]], x: dict[str, str], y: dict[str, str], kind: str
) -> dict[str, Any]:
    ids = [
        i
        for i, k in key.items()
        if k["judge"] == kind and i in x and i in y and NA not in (x[i], y[i])
    ]
    a, b = [x[i] for i in ids], [y[i] for i in ids]
    yes_a, yes_b = [v == "yes" for v in a], [v == "yes" for v in b]
    confusion: dict[str, dict[str, int]] = {}
    for u, v in zip(a, b, strict=True):
        confusion.setdefault(u, {}).setdefault(v, 0)
        confusion[u][v] += 1
    return {
        "n": len(ids),
        "agreement": round(sum(u == v for u, v in zip(a, b, strict=True)) / len(ids), 3)
        if ids
        else None,
        "kappa": _round(cohen_kappa(a, b)),
        "kappa_yes_vs_rest": _round(cohen_kappa([str(v) for v in yes_a], [str(v) for v in yes_b])),
        "confusion": confusion,
    }


def _round(v: float | None) -> float | None:
    return None if v is None else round(v, 3)


def score(folder: Path, labels: Sequence[Path]) -> dict[str, Any]:
    """Agreement per judge; writes report.json, report.md and adjudicate.csv into `folder`."""
    key = read_key(folder / "key.jsonl")
    raters = {p.stem: read_labels(p) for p in labels}
    names = list(raters)
    judged = {i: k["judge_answer"] for i, k in key.items()}
    sets: dict[str, dict[str, str]] = {"judge": judged}
    sets.update({n: {i: lab for i, (lab, _) in r.items()} for n, r in raters.items()})
    final = _read_final(folder / "adjudicate.csv")
    if len(names) >= 2:
        a, b = sets[names[0]], sets[names[1]]
        gold = {i: a[i] for i in a if i in b and a[i] == b[i]}
        gold.update({i: v for i, v in final.items() if i in a and i in b})
        sets["gold"] = gold
    bad = {
        f"{n}:{i}": lab
        for n in names
        for i, lab in sets[n].items()
        if i in key and lab not in (*SCALES[key[i]["judge"]], NA)
    }
    pairs = [("judge", n) for n in names]
    if len(names) >= 2:
        pairs += [(names[0], names[1]), ("judge", "gold")]
    report: dict[str, Any] = {"items": len(key), "labelers": names, "bad_labels": bad, "judges": {}}
    for kind in (SHOP, ERRAND):
        if not any(k["judge"] == kind for k in key.values()):
            continue
        report["judges"][kind] = {
            f"{x} vs {y}": _pair(key, sets[x], sets[y], kind) for x, y in pairs
        }
    if len(names) >= 2:
        _write_adjudicate(folder, key, raters, names, final)
    (folder / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    (folder / "report.md").write_text(_markdown(report), encoding="utf-8")
    return report


def _read_final(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        return {
            r["item_id"]: r["final"].strip().casefold()
            for r in csv.DictReader(f)
            if (r.get("final") or "").strip()
        }


def _write_adjudicate(
    folder: Path,
    key: dict[str, dict[str, Any]],
    raters: dict[str, dict[str, tuple[str, str]]],
    names: list[str],
    final: dict[str, str],
) -> None:
    a, b = raters[names[0]], raters[names[1]]
    fields = [
        "item_id",
        "judge",
        "question",
        "label_a",
        "reason_a",
        "label_b",
        "reason_b",
        "judge_answer",
        "judge_rationale",
        "final",
    ]
    with open(folder / "adjudicate.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for i, k in key.items():
            if i not in a or i not in b or a[i][0] == b[i][0]:
                continue
            w.writerow(
                {
                    "item_id": i,
                    "judge": k["judge"],
                    "question": k["question"][:200],
                    "label_a": a[i][0],
                    "reason_a": a[i][1],
                    "label_b": b[i][0],
                    "reason_b": b[i][1],
                    "judge_answer": k["judge_answer"],
                    "judge_rationale": k["judge_rationale"],
                    "final": final.get(i, ""),
                }
            )


def _markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Judge agreement",
        "",
        f"{report['items']} items; labelers: {', '.join(report['labelers']) or 'none'}.",
        "Kappa is Cohen's, unweighted; `na` items and blank labels are left out.",
        "",
    ]
    if report["bad_labels"]:
        lines += [f"Labels outside the scale (left as given): {report['bad_labels']}", ""]
    for kind, pairs in report["judges"].items():
        lines += [
            f"## {kind} judge",
            "",
            "| pair | n | agreement | kappa | kappa, yes vs rest |",
            "|---|---|---|---|---|",
        ]
        for name, p in pairs.items():
            lines.append(
                f"| {name} | {p['n']} | {_fmt(p['agreement'])} | {_fmt(p['kappa'])} | "
                f"{_fmt(p['kappa_yes_vs_rest'])} |"
            )
        lines.append("")
    return "\n".join(lines)


def _fmt(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.2f}"


# --- CLI -----------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m steward.eval.judge_agreement",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample", help="Write a blind labeling packet")
    s.add_argument("out", type=Path)
    s.add_argument("--shop", nargs="*", type=Path, default=[], help="Shop experiment folders")
    s.add_argument("--errand", nargs="*", type=Path, default=[], help="Live experiment folders")
    s.add_argument("--shop-n", type=int, default=24)
    s.add_argument("--errand-n", type=int, default=16)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--tasks", type=Path, help="Where to find shop tasks (default: tasks/)")
    s.add_argument("--errands", type=Path, default=Path("data/errands"))
    s.add_argument("--force", action="store_true", help="Overwrite an existing packet")
    c = sub.add_parser("score", help="Agreement from filled sheets")
    c.add_argument("folder", type=Path)
    c.add_argument("--labels", nargs="+", type=Path, required=True, help="One sheet per labeler")
    args = parser.parse_args(argv)

    if args.cmd == "sample":
        if (args.out / "key.jsonl").exists() and not args.force:
            parser.error(f"{args.out} already has a packet; pass --force to replace it")
        rng = random.Random(args.seed)
        shop = [it for exp in args.shop if exp.is_dir() for it in shop_items(exp, args.tasks)]
        errands = {e.id: e for e in errand_judge.load_errands(list(args.errands.glob("*.yaml")))}
        live = [it for exp in args.errand if exp.is_dir() for it in errand_items(exp, errands)]
        picked = stratified(shop, args.shop_n, rng) + stratified(live, args.errand_n, rng)
        if not picked:
            parser.error("no judged items whose input matches the cached verdict")
        write_packet(args.out, picked, rng)
        print(
            f"{len(shop)} shop and {len(live)} errand items matched their cached verdicts; "
            f"wrote {len(picked)} to {args.out} (seed {args.seed})"
        )
        by = Counter((it.judge, it.judge_answer) for it in picked)
        print(
            "  judge answers in the sample: "
            + ", ".join(f"{k[0]} {k[1]} {v}" for k, v in sorted(by.items()))
        )
        return 0
    report = score(args.folder, args.labels)
    print((args.folder / "report.md").read_text(encoding="utf-8"))
    return 1 if report["bad_labels"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
