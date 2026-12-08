"""S12: the shopping task generators, on the synthetic index committed under data/index/."""

import json
from pathlib import Path

import pytest

from steward.agent import ScriptedModel
from steward.eval.runner import run_episode
from steward.tasks import load_tasks
from steward.tasks.gen.__main__ import ROOT, generate, main
from steward.tasks.gen.families import HOME, START, _Ctx
from steward.tasks.gen.solver import Want, catalog_world, solve

RECIPES = ROOT / "data" / "recipes" / "v0-synthetic.yaml"
SHOP_TASKS = sorted(ROOT.glob("tasks/*/shop"))


@pytest.fixture
def store():
    sha = json.loads((ROOT / "data/index/v0-synthetic/manifest.json").read_text(encoding="utf-8"))[
        "sha256"
    ]
    return catalog_world(_Ctx("v0-synthetic", sha, "cap").seed(), START)[1]


def test_the_task_files_match_what_the_recipes_generate():
    assert main([str(RECIPES), "--check"]) == 0


@pytest.mark.parametrize("task", [t for d in SHOP_TASKS for t in load_tasks(d)], ids=lambda t: t.id)
def test_doing_nothing_fails_every_generated_task(task):
    assert not run_episode(task, ScriptedModel([])).grade.passed


def test_the_total_decides_not_the_listed_price(store):
    want = Want(
        specs={"capacity_oz": "20", "insulated": "yes", "finish": "stainless"}, max_total_cents=4500
    )
    sol = solve(store, "20 oz insulated tumbler stainless", want, HOME)
    # Three stores list the same tumbler at $35-$36; only one ships it for under $45.
    assert [o.product.store for o in sol.acceptable] == ["bigbox.example"]
    assert sol.best.total_cents == 3_600 + 261
    over = [o for o in sol.near_misses if o.misses[0].startswith("costs")]
    assert {o.product.store for o in over} == {"ridgeline.example", "trailhead.example"}


def test_late_delivery_and_final_sale_are_misses(store):
    late = solve(
        store,
        "custom photo puzzle 500 pieces",
        Want(specs={"pieces": "500"}, arrive_by=START.replace(day=9)),
        HOME,
    )
    assert "craftgifts.example" not in {o.product.store for o in late.acceptable}
    shoes = solve(
        store,
        "courtline low white leather sneakers",
        Want(specs={"color": "white", "style": "low-top"}, options={"size": "8"}, returnable=True),
        HOME,
    )
    assert "kicksdepot.example" not in {o.product.store for o in shoes.acceptable}
    assert any("doesn't take returns" in o.misses[0] for o in shoes.near_misses)


def test_a_want_nothing_fits_is_refused(store):
    with pytest.raises(ValueError, match="nothing the search"):
        solve(store, "tumbler", Want(specs={"capacity_oz": "64"}), HOME)


def test_every_shop_task_names_its_capture_and_errand():
    for task in (t for d in SHOP_TASKS for t in load_tasks(d)):
        assert task.meta and task.meta.source and task.meta.source.errand, task.id
        assert task.meta.source.capture == "2026-12-08-synthetic-a"


def test_twins_are_paired_with_an_original_in_the_same_split():
    tasks = {t.id: t for d in SHOP_TASKS for t in load_tasks(d)}
    twins = [t for t in tasks.values() if t.meta and t.meta.family in ("A1", "A2")]
    assert twins
    for twin in twins:
        assert tasks[twin.meta.pair].split == twin.split


def test_no_files_are_left_from_retired_recipes():
    on_disk = {p.stem for d in SHOP_TASKS for p in Path(d).glob("*.yaml")}
    assert on_disk == {t["id"] for t in generate(RECIPES)}
