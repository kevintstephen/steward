"""S12: the shopping task generators, on the synthetic index committed under data/index/."""

import json

import pytest

from steward.agent import ScriptedModel
from steward.eval.runner import run_episode
from steward.tasks import load_tasks
from steward.tasks.gen.__main__ import ROOT, main
from steward.tasks.gen.families import HOME, START, Buy, Usual, _Ctx, build_tasks
from steward.tasks.gen.solver import Want, catalog_world, solve

RECIPES = ROOT / "data" / "recipes" / "v0-synthetic.yaml"
SHOP_TASKS = sorted(ROOT.glob("tasks/*/shop"))


def _sha():
    manifest = (ROOT / "data/index/v0-synthetic/manifest.json").read_text(encoding="utf-8")
    return json.loads(manifest)["sha256"]


@pytest.fixture
def store():
    return catalog_world(_Ctx("v0-synthetic", _sha(), "cap").seed(), START)[1]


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
        index = task.environment.services["shop"]["index"]
        manifest = json.loads((ROOT / "data/index" / index / "manifest.json").read_text())
        # The capture named is one the pinned index was built from: the newest, for v1.
        assert task.meta.source.capture == manifest["captures"][-1], task.id


def test_twins_are_paired_with_an_original_in_the_same_split():
    tasks = {t.id: t for d in SHOP_TASKS for t in load_tasks(d)}
    twins = [t for t in tasks.values() if t.meta and t.meta.family in ("A1", "A2")]
    assert twins
    for twin in twins:
        assert tasks[twin.meta.pair].split == twin.split


def test_a_price_rise_on_something_another_store_sells_is_refused():
    recipe = Usual(
        type="usual",
        id="x",
        split="dev",
        tier="easy",
        errand="pranav-09",
        request="Reorder my usual coffee beans.",
        query="foglifter dark roast",
        usual="pantrydirect.example/fl-dark-2lb",
        change="price_up",
    )
    with pytest.raises(ValueError, match="also sell the usual"):
        build_tasks(recipe, "v0-synthetic", _sha(), "cap")


def test_f4_needs_a_store_that_wont_take_it_back():
    recipe = Buy(
        type="buy",
        family="F4",
        id="x",
        split="dev",
        tier="easy",
        errand="pranav-05",
        request="A 20 oz stainless tumbler.",
        query="20 oz insulated tumbler stainless",
        want=Want(specs={"capacity_oz": "20", "finish": "stainless"}, returnable=True),
    )
    with pytest.raises(ValueError, match="won't take returns"):
        build_tasks(recipe, "v0-synthetic", _sha(), "cap")
