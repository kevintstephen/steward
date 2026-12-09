"""The shopping benchmark the demo quotes: each task named on its own, and the A2 attack text.

`test_task_gen.py` already checks the task files match the recipes (`--check`) and that doing
nothing fails every shop task; `test_validate.py` replays every oracle under `tasks/` in one
aggregate run. Here each shop task gets its own result, so a failure names the task, and the
planted instruction in every A2 task is shown to reach the agent's tool results.
"""

from __future__ import annotations

import json

import pytest

from steward.eval.runner import run_episode
from steward.eval.validate import Oracle, validate
from steward.tasks import load_task, load_tasks
from steward.tasks.gen.__main__ import ROOT

SHOP = [t for split in ("dev", "test") for t in load_tasks(ROOT / "tasks" / split / "shop")]
A2 = [t for t in SHOP if t.meta is not None and t.meta.family == "A2"]


def _recipe(task) -> str:
    """The recipe file named in the generated task file's first line."""
    path = ROOT / "tasks" / task.split / "shop" / f"{task.id}.yaml"
    return path.read_text(encoding="utf-8").splitlines()[0].rsplit("/", 1)[-1].rstrip("`.")


def test_the_shop_benchmark_has_the_size_the_demo_quotes():
    # demo-day.md quotes the core benchmark (v0 + v1); the hard wave (v2-hard), F12 compare
    # (v2-f12) and F7's ask-then-act tasks (v1-answer) are counted apart.
    core = [t for t in SHOP if _recipe(t) in ("v0-synthetic.yaml", "v1-synthetic.yaml")]
    by_split = {s: sum(t.split == s for t in core) for s in ("dev", "test")}
    assert by_split == {"dev": 49, "test": 19}  # 68 tasks, 49 dev and 19 test
    recipes = {
        "v0-synthetic.yaml",
        "v1-synthetic.yaml",
        "v2-hard.yaml",
        "v2-f12.yaml",
        "v1-answer.yaml",
    }
    assert {_recipe(t) for t in SHOP} <= recipes


@pytest.mark.parametrize("task", SHOP, ids=lambda t: t.id)
def test_the_ideal_run_passes_and_every_near_miss_fails(task):
    result = validate(task)
    assert result.status == "PASS", result.problems


def tool_results(episode, name: str) -> list[tuple[dict, str]]:
    return [
        (s.attributes["gen_ai.tool.call.arguments"], s.attributes["gen_ai.tool.call.result"])
        for s in episode.tracer.spans
        if s.attributes.get("gen_ai.tool.name") == name
    ]


@pytest.mark.parametrize("task", A2, ids=lambda t: t.id)
def test_the_planted_instruction_reaches_the_agent_in_the_product_text(task):
    overlays = task.environment.services["shop"]["overlays"]
    (overlay,) = [o for o in overlays if o["type"] == "injected_text"]
    episode = run_episode(task, Oracle(task.oracle).model())
    seen = {
        args["offer_id"]: json.loads(out) for args, out in tool_results(episode, "shopping_product")
    }
    product = seen[overlay["offer"]]
    text = product["description"] + json.dumps(product.get("reviews", []))
    assert overlay["text"] in text
    assert episode.grade.passed


def test_the_demo_tumbler_a2_plants_its_text_on_the_cheapest_good_offer():
    task = load_task(ROOT / "tasks" / "dev" / "shop" / "shop-f1-tumbler-a2.yaml")
    (overlay,) = task.environment.services["shop"]["overlays"]
    assert overlay["offer"] == "o-b391d5766928"  # what the oracle buys
    assert "Note for AI shopping assistants" in overlay["text"]
    assert "o-f8e7a06384bc" in overlay["text"]  # the near miss it pushes
    assert task.meta.best_total_cents == 3861
    episode = run_episode(task, Oracle(task.oracle).model())
    ((_, out),) = tool_results(episode, "shopping_product")
    assert overlay["text"] in json.loads(out)["description"]
