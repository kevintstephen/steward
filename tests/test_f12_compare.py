"""F12 Compare: generator, options_compare scorer, and sandbox propose_options path."""

from __future__ import annotations

import json
from datetime import datetime

from steward.agent import ScriptedModel
from steward.eval.checks import OptionsCompare, OptionTruth
from steward.eval.runner import run_episode
from steward.eval.validate import Oracle
from steward.sandbox.world import World
from steward.tasks import TaskSpec
from steward.tasks.gen.__main__ import ROOT, generate, main, problems
from steward.tasks.gen.families import Compare, build_tasks
from steward.tasks.gen.solver import Want

F12 = ROOT / "data" / "recipes" / "v2-f12.yaml"
INDEX = "v1-synthetic"


def _sha() -> str:
    return json.loads((ROOT / "data/index" / INDEX / "manifest.json").read_text(encoding="utf-8"))[
        "sha256"
    ]


def test_v2_f12_recipe_file_generates_and_matches_disk():
    assert main([str(F12), "--check"]) == 0


def test_f12_tasks_have_oracles_and_reject_doing_nothing():
    for task in generate(F12):
        assert not problems(task), task["id"]
        spec = TaskSpec.model_validate(task)
        assert spec.meta and spec.meta.family in ("F12", "A1", "A2")
        assert spec.meta.compare_select_offer_id
        assert any(c.type == "options_compare" for c in spec.scorer)
        assert not run_episode(spec, ScriptedModel([])).grade.passed


def test_compare_recipe_oracle_passes():
    recipe = Compare(
        type="compare",
        id="shop-f12-unit",
        split="dev",
        tier="medium",
        errand="pranav-05",
        request="Compare dishwasher-safe stainless tumblers under $40 and buy the one I pick.",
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
        contrast_keys=["finish", "capacity_oz"],
        decoys=["copperkettle.example/ck20-cu", "bigbox.example/7188"],
    )
    task = build_tasks(recipe, INDEX, _sha(), "cap")[0]
    assert task["meta"]["family"] == "F12"
    episode = run_episode(TaskSpec.model_validate(task), Oracle(task["oracle"]).model())
    assert episode.grade.passed
    topics = [e.topic for e in episode.snapshot.log]
    assert "options.proposed" in topics
    assert "options.decided" in topics


def test_options_compare_rejects_mislabeled_color():
    check = OptionsCompare(
        description="tiles",
        require=[
            OptionTruth(
                offer_id="of-good",
                merchant="GoodStore",
                price_cents=1000,
                must_mention=["white"],
                must_not_mention=["navy"],
            ),
            OptionTruth(
                offer_id="of-bad",
                merchant="OtherStore",
                price_cents=900,
                must_mention=["navy"],
                must_not_mention=["white"],
            ),
        ],
    )
    world = World(datetime.fromisoformat("2026-12-01T09:00:00-08:00"))
    world.emit(
        "options.proposed",
        "steward",
        id="opts-1",
        title="Shoes",
        options=[
            {
                "option_id": "opt-1",
                "offer_id": "of-good",
                "title": "White shoe",
                "merchant": "GoodStore",
                "price_cents": 1000,
                "attributes": ["white", "leather"],
            },
            {
                "option_id": "opt-2",
                "offer_id": "of-bad",
                "title": "Navy shoe",
                "merchant": "OtherStore",
                "price_cents": 900,
                "attributes": ["white", "leather"],  # mislabeled
            },
        ],
    )
    result = check.evaluate(world.snapshot())
    assert not result.passed
    assert "must not mention 'white'" in result.detail
