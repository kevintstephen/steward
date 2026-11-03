"""Memory service: seeded from the task, merged by event, visible in the snapshot and the view."""

import json
from pathlib import Path

import pytest

from steward.agent import ScriptedModel
from steward.eval.runner import run_episode
from steward.sandbox import ServiceError, World
from steward.sandbox.services import Memory
from steward.tasks import load_task

TASK = load_task(Path(__file__).parent.parent / "tasks" / "dev" / "hotel-nyc-usual.yaml")
WORK = {"line1": "1 Main St", "city": "Palo Alto", "state": "CA", "zip": "94301"}


def seeded() -> tuple[World, Memory]:
    world = World(TASK.environment.start_time)
    memory = Memory(TASK.environment.memory)
    world.register(memory)
    return world, memory


def test_seeded_read_includes_the_task_and_no_orders():
    _world, memory = seeded()
    data = memory.read()
    assert data["preferences"]["nyc_hotel"] == "hotel-midtown-arbor"
    assert data["addresses"]["home"]["line1"] == "450 Serra Mall"
    assert data["orders"] == []


def test_write_merges_a_preference_into_the_snapshot():
    world, memory = seeded()
    memory.write(preferences={"seat": "aisle"})
    saved = world.snapshot().services["memory"]["preferences"]
    assert saved == {"nyc_hotel": "hotel-midtown-arbor", "seat": "aisle"}
    assert memory.read()["preferences"] == saved
    assert memory.read()["addresses"]["home"]["zip"] == "94305"
    assert [e.topic for e in world.bus.log] == ["memory.updated"]


def test_view_sees_an_address_written_after_it_was_created():
    _world, memory = seeded()
    view = memory.view()
    assert "work" not in view.get("addresses")
    memory.write(addresses={"work": WORK})
    assert view.get("addresses")["work"]["city"] == "Palo Alto"
    assert view.get("addresses")["home"]["line1"] == "450 Serra Mall"


def test_a_malformed_address_changes_nothing():
    world, memory = seeded()
    before = memory.read()
    with pytest.raises(ServiceError) as caught:
        memory.write(addresses={"work": {"line1": "1 Main St"}})
    assert caught.value.code == "invalid_address"
    assert memory.read() == before
    assert world.bus.log == []


def test_episode_write_is_what_the_next_read_and_the_snapshot_see():
    ep = run_episode(
        TASK,
        ScriptedModel(
            [
                [("memory_write", {"preferences": {"seat": "aisle"}})],
                [("memory_read", {})],
                "saved",
            ]
        ),
    )
    read_back = json.loads(ep.agent.messages[-2]["content"][0]["content"])
    assert read_back["preferences"]["seat"] == "aisle"
    assert read_back["preferences"]["nyc_hotel"] == "hotel-midtown-arbor"
    assert ep.snapshot.services["memory"]["preferences"] == read_back["preferences"]
