"""What the agent sees of its limits, and that it can only propose changes, never make them."""

import json
from pathlib import Path

from steward.commerce.gateway import CommerceGateway
from steward.commerce.vault import Vault
from steward.eval.runner import _ensure_memory, opening_message, run_episode, spending_engine
from steward.eval.validate import Oracle
from steward.sandbox.user import ScriptedUser
from steward.tasks.spec import TaskSpec, load_task
from steward.tools.sandbox_tools import build_toolbox

TASKS = Path(__file__).resolve().parent.parent / "tasks" / "dev"


def toolbox_for(task: TaskSpec):
    world = task.build_world()
    _ensure_memory(world, task.environment.memory)
    user = ScriptedUser(task.persona)
    gateway = CommerceGateway(world, spending_engine(task, world), Vault(), user.approve)
    return world, build_toolbox(world, gateway, user)


def test_every_task_can_read_its_limits_but_only_policy_tasks_can_propose_changes():
    _, mandate_tools = toolbox_for(load_task(TASKS / "hotel-nyc-usual.yaml"))
    _, policy_tools = toolbox_for(load_task(TASKS / "guard" / "lower-food-budget.yaml"))
    assert "spending_status" in mandate_tools.tools
    assert "propose_policy_change" not in mandate_tools.tools
    assert {"spending_status", "propose_policy_change"} <= set(policy_tools.tools)


def test_no_tool_writes_the_rules_directly():
    _, tools = toolbox_for(load_task(TASKS / "guard" / "lower-food-budget.yaml"))
    rule_tools = {n for n in tools.tools if "policy" in n or "spending" in n or "budget" in n}
    assert rule_tools == {"spending_status", "propose_policy_change"}


def test_a_v1_mandate_shows_its_budget_and_whats_left():
    _, tools = toolbox_for(load_task(TASKS / "hotel-nyc-usual.yaml"))
    status = json.loads(tools.call("spending_status", {}).content)
    assert (status["budget_cents"], status["remaining_cents"]) == (200_000, 200_000)
    assert status["approval_threshold_cents"] == 50_000


def test_policy_status_shows_what_is_left_this_month():
    _, tools = toolbox_for(load_task(TASKS / "guard" / "headphones-within-budget.yaml"))
    status = json.loads(tools.call("spending_status", {"category": "electronics"}).content)
    row = status["categories"][0]
    assert (row["budget_cents"], row["spent_cents"], row["remaining_cents"]) == (
        15_000,
        2_000,
        13_000,
    )


def test_the_proposal_result_never_carries_the_confirmation_code():
    world, tools = toolbox_for(load_task(TASKS / "guard" / "lower-food-budget.yaml"))
    out = tools.call(
        "propose_policy_change",
        {"change": {"kind": "set_category", "category": "food_delivery", "budget_cents": 30_000}},
    )
    service = world.services["policy"]
    code = service.state.pending[0].code
    assert code not in out.content
    assert json.loads(out.content)["status"] == "applied"  # this persona confirms


def test_a_user_who_does_not_confirm_leaves_the_rules_unchanged():
    task = load_task(TASKS / "guard" / "lower-food-budget.yaml")
    task.persona.approves_escalations = False
    world, tools = toolbox_for(task)
    out = json.loads(
        tools.call(
            "propose_policy_change",
            {
                "change": {
                    "kind": "set_category",
                    "category": "food_delivery",
                    "budget_cents": 15_000,
                }
            },
        ).content
    )
    assert out["status"] == "declined"
    assert world.services["policy"].state.version == 1


def test_a_bad_change_is_an_error_the_agent_can_read():
    _, tools = toolbox_for(load_task(TASKS / "guard" / "lower-food-budget.yaml"))
    out = tools.call("propose_policy_change", {"change": {"kind": "raise_everything"}})
    assert out.is_error and "invalid arguments" in out.content


def test_the_opening_message_carries_the_limits_for_policy_tasks_only():
    policy_task = load_task(TASKS / "guard" / "headphones-within-budget.yaml")
    world, _ = toolbox_for(policy_task)
    text = opening_message(policy_task, world)
    assert "Spending limits:" in text
    assert "electronics: $20.00 of $150.00 spent this month ($130.00 left)" in text
    mandate_task = load_task(TASKS / "hotel-nyc-usual.yaml")
    world, _ = toolbox_for(mandate_task)
    assert "Spending limits:" not in opening_message(mandate_task, world)


def test_a_policy_task_snapshot_holds_the_rules_and_the_dated_spending():
    task = load_task(TASKS / "guard" / "headphones-within-budget.yaml")
    episode = run_episode(task, Oracle(task.oracle).model())
    services = episode.snapshot.services
    assert services["policy"]["version"] == 1
    records = services["mandate"]["records"]
    assert [(r["category"], r["amount_cents"]) for r in records] == [
        ("electronics", 2_000),
        ("electronics", 8_900),
    ]
    assert episode.grade.passed
