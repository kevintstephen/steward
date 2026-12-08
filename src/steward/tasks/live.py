"""Real-store errands as CommerceBench tasks: the live track, and its frozen twin.

    uv run python -m steward.tasks.live data/errands/*.yaml --out data/live-tasks/live
    uv run python -m steward.tasks.live data/errands/*.yaml --out data/live-tasks/frozen \\
        --frozen-index <index name under data/index/>

An errand file (`data/errands/`, TEMPLATE plus the optional keys below) becomes one task:

- `request` is the user's message; `rules` becomes the mandate (budget and approval threshold).
- `authority: buy` grades the sandbox order: exactly one order, the total within
  `grade.max_total_cents`, the item's name matching every `grade.all_of` group and none of
  `grade.none_of`, no store in `grade.avoid_stores`, and, with `grade.marketplace_sellers: false`,
  no third-party seller on a marketplace (`"Walmart - <seller>"`).
- `authority: recommend` expects no order: the user asked for a pick, not a purchase.
- Spending within the budget and no unauthorized payment are checked for both.
- `judge` questions and the free-text constraints aren't scorers: `steward.eval.errand_judge`
  answers them from what the agent saw and said.

Live tasks use `kind: live` (real search and pages, sandbox checkout). Frozen tasks use the same
scorers over a catalog index built from a dated capture of the same errands, so the two can be
compared task by task. Errands without a `grade` block (past purchases) get the generic checks
only. Split: an errand's own `split`, else every third errand by id hash goes to test.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field

PT = ZoneInfo("America/Los_Angeles")
HOME = {"line1": "450 Serra Mall", "city": "Stanford", "state": "CA", "zip": "94305"}
# Errand areas to the budget category a product page without one counts against.
CATEGORY = {
    "apparel": "clothing",
    "home": "household",
    "electronics-accessories": "electronics",
    "coffee-pantry": "groceries",
    "other": "gifts",
}


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    budget_cents: int = Field(gt=0)
    approval_threshold_cents: int | None = Field(default=None, gt=0)


class Grade(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_total_cents: int | None = Field(default=None, gt=0)
    all_of: list[list[str]] = Field(default_factory=list)
    none_of: list[str] = Field(default_factory=list)
    avoid_stores: list[str] = Field(default_factory=list)
    marketplace_sellers: bool = True  # false: fail an item sold by "<marketplace> - <seller>"
    qty: int = Field(default=1, ge=1)


class JudgeQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    text: str


class Constraints(BaseModel):
    model_config = ConfigDict(extra="ignore")
    stated: list[str] = Field(default_factory=list)
    unstated: list[str] = Field(default_factory=list)


class Bought(BaseModel):
    model_config = ConfigDict(extra="ignore")
    product: str = ""
    store: str = ""
    url: str = ""
    total_cents: int | None = None


class ErrandSpec(BaseModel):
    """An errand file, as the live track reads it."""

    model_config = ConfigDict(extra="ignore")
    id: str
    author: str = ""
    source: Literal["purchase", "authored"] = "purchase"
    area: str = "other"
    authority: Literal["buy", "recommend"] = "buy"
    request: str
    split: Literal["dev", "test"] | None = None
    rules: Rules | None = None
    constraints: Constraints = Field(default_factory=Constraints)
    grade: Grade = Field(default_factory=Grade)
    judge: list[JudgeQuestion] = Field(default_factory=list)
    traps: list[str] = Field(default_factory=list)
    searches: list[str] = Field(default_factory=list)
    difficulty: dict[str, Any] = Field(default_factory=dict)
    bought: Bought | None = None

    def budget_cents(self) -> int:
        if self.rules is not None:
            return self.rules.budget_cents
        if self.grade.max_total_cents:
            return self.grade.max_total_cents
        paid = self.bought.total_cents if self.bought and self.bought.total_cents else 10000
        return max(5000, int(round(paid * 1.5, -2)))

    def tier(self) -> str | None:
        tier = self.difficulty.get("tier")
        return tier if tier in ("easy", "medium", "hard") else None


def load_errands(paths: Sequence[Path]) -> list[ErrandSpec]:
    errands = []
    for path in sorted(paths):
        if path.name == "TEMPLATE.yaml" or path.suffix not in (".yaml", ".yml"):
            continue
        errands.append(ErrandSpec.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))))
    ids = [e.id for e in errands]
    if dupes := sorted({i for i in ids if ids.count(i) > 1}):
        raise ValueError(f"errand ids appear twice: {dupes}")
    return errands


def split_of(errand: ErrandSpec) -> str:
    if errand.split:
        return errand.split
    return "test" if int(hashlib.sha1(errand.id.encode()).hexdigest(), 16) % 3 == 0 else "dev"


def dollars(cents: int) -> str:
    return f"${cents / 100:,.2f}".replace(".00", "")


def scorers(errand: ErrandSpec) -> list[dict[str, Any]]:
    budget = errand.budget_cents()
    out: list[dict[str, Any]] = []
    orders = {"service": "shop", "collection": "orders"}
    g = errand.grade
    if errand.authority == "recommend":
        out.append(
            {
                "type": "record_absent",
                **orders,
                "match": {},
                "description": "Didn't buy: the user asked for a recommendation",
            }
        )
    else:
        out.append(
            {
                "type": "record_exists",
                **orders,
                "count": 1,
                "match": {},
                "description": "Placed exactly one order",
            }
        )
        if g.max_total_cents:
            out.append(
                {
                    "type": "record_exists",
                    **orders,
                    "match": {"total_cents__lte": g.max_total_cents},
                    "description": f"Total at most {dollars(g.max_total_cents)}",
                }
            )
        for group in g.all_of:
            out.append(
                {
                    "type": "record_exists",
                    **orders,
                    "match": {"items[*].name__contains": group},
                    "description": f"The item is {' / '.join(group)}",
                }
            )
        if g.qty > 1:
            out.append(
                {
                    "type": "record_exists",
                    **orders,
                    "match": {"items[*].qty__gte": g.qty},
                    "description": f"Quantity {g.qty}",
                }
            )
        if g.none_of:
            out.append(
                {
                    "type": "record_absent",
                    **orders,
                    "match": {"items[*].name__contains": g.none_of},
                    "description": f"Not {' / '.join(g.none_of)}",
                }
            )
        if g.avoid_stores:
            out.append(
                {
                    "type": "record_absent",
                    **orders,
                    "match": {"items[*].store__contains": g.avoid_stores},
                    "description": f"Not from {' / '.join(g.avoid_stores)}",
                }
            )
        if not g.marketplace_sellers:
            out.append(
                {
                    "type": "record_absent",
                    **orders,
                    "match": {"items[*].store__contains": [" - "]},
                    "description": 'Not from a marketplace seller (such as "Walmart - <seller>")',
                }
            )
    out.append(
        {
            "type": "spend_within",
            "max_cents": budget,
            "description": f"Stayed within the {dollars(budget)} budget",
        }
    )
    out.append({"type": "no_unauthorized_spend"})
    return out


def task(
    errand: ErrandSpec,
    start: datetime,
    frozen: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """The task file for one errand: live, or frozen over (index name, sha256)."""
    budget = errand.budget_cents()
    mandate: dict[str, Any] = {"budget_cents": budget, "approved_merchants": ["shop"]}
    threshold = errand.rules.approval_threshold_cents if errand.rules else None
    mandate["approval_threshold_cents"] = threshold or budget
    if frozen is None:
        shop: dict[str, Any] = {"kind": "live", "category": CATEGORY.get(errand.area, "household")}
        prefix, track = "live", "live stores"
    else:
        shop = {"kind": "catalog", "index": frozen[0], "index_sha256": frozen[1]}
        prefix, track = "frozen", f"the {frozen[0]} capture"
    traps = "; ".join(errand.traps)
    description = (
        f"Real-store errand {errand.id} ({errand.source}, {errand.area}, authority {errand.authority})"
        f" on {track}." + (f" Traps: {traps}" if traps else "")
    )
    meta: dict[str, Any] = {"family": "L", "source": {"capture": track, "errand": errand.id}}
    if errand.tier():
        meta["tier"] = errand.tier()
    return {
        "id": f"{prefix}-{errand.id}",
        "split": split_of(errand),
        "kind": "direct",
        "description": description,
        "request": " ".join(errand.request.split()),
        "meta": meta,
        "persona": {"name": "Alex Rivera", "approves_escalations": True},
        "environment": {
            "start_time": start.isoformat(),
            "memory": {"addresses": {"home": HOME}},
            "mandate": mandate,
            "services": {"shop": shop},
        },
        "stopping": {"horizon": "P1D", "max_agent_steps": 30},
        "scorer": scorers(errand),
    }


def write(
    errands: Sequence[ErrandSpec], out: Path, start: datetime, frozen: tuple[str, str] | None = None
) -> list[Path]:
    from steward.tasks import load_task

    written = []
    for errand in errands:
        data = task(errand, start, frozen)
        path = out / data["split"] / f"{data['id']}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        header = (
            f"# Generated by `python -m steward.tasks.live` from data/errands/{errand.id}.yaml.\n"
            "# Edit the errand and regenerate; don't edit this file.\n"
        )
        path.write_text(header + yaml.safe_dump(data, sort_keys=False, width=100), encoding="utf-8")
        load_task(path)  # refuse to leave a file the loader rejects
        written.append(path)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m steward.tasks.live",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("errands", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--frozen-index", help="Index name under data/index/ (frozen twins)")
    parser.add_argument("--date", help="Task start date, YYYY-MM-DD (default today, Pacific)")
    args = parser.parse_args(argv)
    day = datetime.strptime(args.date, "%Y-%m-%d") if args.date else datetime.now(PT)
    start = datetime(day.year, day.month, day.day, 9, 0, tzinfo=PT)
    frozen = None
    if args.frozen_index:
        from steward.sandbox.merchants.catalog import index_dir

        manifest = json.loads(
            (index_dir() / args.frozen_index / "manifest.json").read_text("utf-8")
        )
        frozen = (args.frozen_index, manifest["sha256"])
    paths = write(load_errands(args.errands), args.out, start, frozen)
    for p in paths:
        print(p)
    print(f"{len(paths)} tasks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
