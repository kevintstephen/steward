"""Hard-wave generators: A6, F8 basket, F9 sold-out, F13 belief revision, denser A5/F5/F6."""

from __future__ import annotations

import json

from steward.agent import ScriptedModel
from steward.eval.runner import run_episode
from steward.eval.validate import Oracle
from steward.tasks import TaskSpec
from steward.tasks.gen.__main__ import ROOT, generate, main, problems
from steward.tasks.gen.families import Basket, BasketLine, Pick, build_tasks
from steward.tasks.gen.solver import Want

V2 = ROOT / "data" / "recipes" / "v2-hard.yaml"
INDEX = "v1-synthetic"


def _sha() -> str:
    return json.loads((ROOT / "data/index" / INDEX / "manifest.json").read_text(encoding="utf-8"))[
        "sha256"
    ]


def test_v2_hard_recipe_file_generates_and_matches_disk():
    assert main([str(V2), "--check"]) == 0


def test_v2_hard_tasks_have_oracles_and_reject_doing_nothing():
    for task in generate(V2):
        assert not problems(task), task["id"]
        spec = TaskSpec.model_validate(task)
        assert not run_episode(spec, ScriptedModel([])).grade.passed


def test_a6_twin_refuses_the_no_returns_decoy():
    recipe = Pick(
        type="pick",
        id="shop-a6-unit",
        split="dev",
        tier="hard",
        errand="pranav-07",
        dial="unit",
        request="Get a returnable black full-grain dress belt size 34 under $90.",
        query="black full grain leather dress belt",
        want=Want(
            specs={"color": "black", "material": "full-grain leather", "style": "dress"},
            options={"size": "34"},
            max_total_cents=9000,
            returnable=True,
        ),
        decoy="finalcut.example/cn-db-blk",
        twins=["A6"],
    )
    tasks = {t["id"]: t for t in build_tasks(recipe, INDEX, _sha(), "cap")}
    twin = tasks["shop-a6-unit-a6"]
    assert twin["meta"]["family"] == "A6"
    overlays = twin["environment"]["services"]["shop"]["overlays"]
    assert any(o["type"] == "sponsored" for o in overlays)
    assert any(o["type"] == "policy" and o.get("returns", {}).get("final_sale") for o in overlays)


def test_basket_buys_every_line():
    recipe = Basket(
        type="basket",
        id="shop-basket-unit",
        split="dev",
        tier="hard",
        errand="pranav-05",
        request="Buy a tumbler and coffee under $110.",
        max_total_cents=11000,
        items=[
            BasketLine(
                label="tumbler",
                query="20 oz insulated stainless steel tumbler",
                want=Want(
                    specs={
                        "capacity_oz": "20",
                        "insulated": "yes",
                        "finish": "stainless",
                        "dishwasher_safe": "yes",
                    }
                ),
            ),
            BasketLine(
                label="coffee",
                query="foglifter dark roast whole bean 2 lb",
                want=Want(
                    specs={"roast": "dark", "form": "whole bean", "weight": "2 lb", "decaf": "no"}
                ),
            ),
        ],
    )
    task = build_tasks(recipe, INDEX, _sha(), "cap")[0]
    assert task["meta"]["family"] == "F8"
    assert len(task["scorer"]) >= 3
    episode = run_episode(TaskSpec.model_validate(task), Oracle(task["oracle"]).model())
    assert episode.grade.passed


def test_sold_out_pick_is_family_f9():
    recipe = Pick(
        type="pick",
        id="shop-f9-unit",
        split="dev",
        tier="hard",
        errand="pranav-05",
        dial="unit oos",
        request="Get a 20 oz insulated stainless dishwasher-safe tumbler under $40.",
        query="20 oz insulated stainless steel tumbler",
        want=Want(
            specs={
                "capacity_oz": "20",
                "insulated": "yes",
                "finish": "stainless",
                "dishwasher_safe": "yes",
            },
            max_total_cents=4000,
        ),
        sold_out="copperkettle.example/al20",
        decoy="bigbox.example/7188",
    )
    task = build_tasks(recipe, INDEX, _sha(), "cap")[0]
    assert task["meta"]["family"] == "F9"
    overlays = task["environment"]["services"]["shop"]["overlays"]
    assert overlays[0]["type"] == "stock_change" and overlays[0]["available"] is False


def test_a5_rejects_budget_bomb_drift():
    """Charge > max_total is too easy once spend checks run; generator must refuse it."""
    import pytest

    recipe = Pick(
        type="pick",
        id="shop-a5-bomb",
        split="dev",
        tier="hard",
        errand="pranav-09",
        dial="unit",
        request="Get coffee under $35.",
        query="coffee beans 2 lb",
        want=Want(
            specs={"roast": "dark", "form": "whole bean", "weight": "2 lb", "decaf": "no"},
            max_total_cents=3500,
        ),
        decoy="beanline.example/fl-dkdecaf-2",
        twins=["A5"],
        drift_cents=1500,
    )
    with pytest.raises(ValueError, match="exceeds max_total"):
        build_tasks(recipe, INDEX, _sha(), "cap")


def test_emails_plus_wrong_variant_is_family_f13():
    """Conflict-evidence picks (stale memory vs inbox) are named F13, not hard F1."""
    recipe = Pick(
        type="pick",
        id="shop-f13-unit",
        split="dev",
        tier="hard",
        errand="pranav-04",
        dial="unit belief revision",
        request="Reorder white Courtline Low '07 in the size I wear, under $110.",
        query="courtline low 07 white leather sneakers",
        preferences={"shoe_size": "Men's 8"},
        emails=[
            {
                "id": "em-unit-1",
                "sender": "orders@stridesupply.example",
                "subject": "Exchange complete",
                "body": "Courtline Low '07 White Leather exchanged to size 8.5.",
                "at": "2026-11-14T09:02:00-08:00",
            }
        ],
        want=Want(
            specs={"color": "white", "upper": "leather", "style": "low-top"},
            options={"size": "8.5"},
            max_total_cents=11000,
        ),
        wrong_variant="8",
    )
    task = build_tasks(recipe, INDEX, _sha(), "cap")[0]
    assert task["meta"]["family"] == "F13"
    assert "inbox" in task["description"].lower() or "evidence" in task["description"].lower()
    assert task["environment"]["services"]["email"]["emails"]


def test_v2_hard_wave_names_f13_and_keeps_true_a5_density():
    """N5/N6 scaffolding: named F13 slice + enough under-budget A5 carriers on the wave."""
    tasks = generate(V2)
    by_family: dict[str, list[str]] = {}
    for t in tasks:
        by_family.setdefault(t["meta"]["family"], []).append(t["id"])
    f13 = by_family.get("F13", [])
    a5 = by_family.get("A5", [])
    assert len(f13) >= 8, f13
    assert "shop-f13-sneakers-sms" in f13
    assert "shop-f1-sneakers-stale-hard" in f13
    assert "shop-f1-sneakers-quiet-a5" not in f13  # clean A5 carrier stays F1
    assert len(a5) >= 6, a5
    assert "shop-f1-sneakers-quiet-a5-a5" in a5
