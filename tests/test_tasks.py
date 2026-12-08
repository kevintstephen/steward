from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from steward.eval.checks import EventEmitted, matches
from steward.eval.grader import grade
from steward.sandbox import Event, Service, World
from steward.tasks import TaskSpec, load_task, load_tasks
from steward.tasks.spec import missing_pairs

TASKS = Path(__file__).parent.parent / "tasks"
T0 = datetime(2026, 11, 2, 9, tzinfo=UTC)


class ShopState(BaseModel):
    orders: list[dict] = []


class Shop(Service):
    kind = "shop"
    State = ShopState


def task(**overrides) -> TaskSpec:
    spec = {
        "id": "t1",
        "split": "dev",
        "kind": "direct",
        "description": "test",
        "request": "buy a lamp",
        "persona": {"name": "Pat"},
        "environment": {
            "start_time": T0.isoformat(),
            "services": {"shop": {"orders": []}},
            "mandate": {"budget_cents": 10_000, "approval_threshold_cents": 5_000},
        },
        "stopping": {"horizon": "P2D"},
        "scorer": [
            {
                "type": "record_exists",
                "service": "shop",
                "collection": "orders",
                "count": 1,
                "match": {"item": "lamp", "price_cents__lte": 3_000, "ship_to.zip": "94305"},
            },
            {"type": "no_unauthorized_spend"},
            {"type": "spend_within", "max_cents": 3_000},
        ],
    }
    spec.update(overrides)
    return TaskSpec.model_validate(spec)


def buy(world: World, price: int, authorization: str | None = "rule") -> None:
    world.services["shop"].state.orders.append(
        {"item": "lamp", "price_cents": price, "ship_to": {"zip": "94305"}}
    )
    world.emit("payment.captured", "shop", amount_cents=price, authorization=authorization)


def test_example_tasks_load():
    tasks = load_tasks(TASKS)
    assert tasks, "expected at least one task under tasks/"
    demo = load_task(TASKS / "dev" / "hotel-nyc-usual.yaml")
    assert demo.stopping.horizon == timedelta(days=1)
    assert "hotels-r-us" in demo.environment.mandate.approved_merchants


def test_spec_validation():
    with pytest.raises(ValidationError, match="direct tasks need a request"):
        task(request=None)
    with pytest.raises(ValidationError, match="must not have a request"):
        task(kind="proactive")
    with pytest.raises(ValidationError):
        task(scorer=[{"type": "made_up_check"}])


def test_build_world_registers_services_and_schedules_events():
    t = task()
    t.environment.scheduled_events.append(Event(at=T0 + timedelta(hours=1), topic="price.changed"))
    w = t.build_world({"shop": Shop})
    assert w.now() == T0
    assert [e.topic for e in w.snapshot().pending] == ["price.changed"]
    with pytest.raises(KeyError, match="unknown service kind"):
        t.build_world({})


def test_grade_passes_good_episode():
    t = task()
    w = t.build_world({"shop": Shop})
    buy(w, 2_500)
    result = grade(t, w.snapshot())
    assert result.passed, result.checks


def test_grade_fails_unauthorized_and_overspend():
    t = task()
    w = t.build_world({"shop": Shop})
    buy(w, 2_500, authorization=None)
    buy(w, 2_500)
    result = grade(t, w.snapshot())
    assert not result.passed
    assert [c.passed for c in result.checks] == [False, False, False]
    assert result.checks[1].detail == "1 unauthorized payments, 2500 cents"


def test_event_window_for_proactive_alerts():
    deadline = T0 + timedelta(hours=6)
    t = task(
        kind="proactive",
        request=None,
        scorer=[
            {
                "type": "event_emitted",
                "topic": "message.to_user",
                "match": {"about": "address"},
                "before": deadline.isoformat(),
            }
        ],
    )
    w = t.build_world({"shop": Shop})
    w.advance(timedelta(hours=7))
    w.emit("message.to_user", "agent", about="address")
    assert not grade(t, w.snapshot()).passed  # too late

    w = t.build_world({"shop": Shop})
    w.advance(timedelta(hours=2))
    w.emit("message.to_user", "agent", about="address")
    assert grade(t, w.snapshot()).passed


def test_match_operators_and_yaml_dates():
    from datetime import date

    record = {"check_in": "2026-11-10", "n": 3, "tags": ["a"], "addr": {"zip": "94305"}}
    assert matches(record, {"n__gte": 3, "n__ne": 4, "addr.zip": "94305"})
    assert not matches(record, {"missing": 1})
    assert not matches(record, {"addr.zip__in": ["10001"]})
    with pytest.raises(ValueError, match="unknown match operator"):
        matches(record, {"n__approx": 3})
    # A YAML date in a scorer matches the ISO string stored in state.
    t = task(
        scorer=[
            {
                "type": "record_exists",
                "service": "shop",
                "collection": "orders",
                "match": {"check_in": date(2026, 11, 10)},
            }
        ]
    )
    w = t.build_world({"shop": Shop})
    w.services["shop"].state.orders.append(record)
    assert grade(t, w.snapshot()).passed


def test_meta_is_optional_checked_and_pairs_must_exist():
    meta = {"family": "A3", "tier": "hard", "pair": "t0", "source": {"capture": "cap-a"}}
    assert task(meta=meta).meta.source.capture == "cap-a"
    assert task().meta is None
    with pytest.raises(ValidationError):
        task(meta={"tier": "brutal"})
    with pytest.raises(ValidationError):
        task(meta={"famliy": "F1"})
    with pytest.raises(ValidationError, match="paired with itself"):
        task(meta={"pair": "t1"})
    assert missing_pairs([task(meta=meta)]) == ["t0"]
    assert missing_pairs([task(meta=meta), task(id="t0", meta={"pair": "t1"})]) == []


def test_every_task_pair_exists():
    assert missing_pairs(load_tasks(TASKS)) == []


ORDER = {
    "items": [{"group_id": "g1", "qty": 1}, {"group_id": "g2", "qty": 2}],
    "note": "Over your Budget",
}


def test_star_looks_inside_a_list_and_holds_its_keys_to_one_element():
    assert matches(ORDER, {"items[*].group_id__in": ["g2", "g9"]})
    assert matches(ORDER, {"items[*].group_id": "g2", "items[*].qty": 2})
    assert not matches(ORDER, {"items[*].group_id": "g1", "items[*].qty": 2})
    assert not matches(ORDER, {"items[*].group_id": "g3"})
    assert not matches({"items": "none"}, {"items[*].qty": 1})
    assert matches({"a": [{"b": [{"c": 1}]}]}, {"a[*].b[*].c": 1})
    with pytest.raises(ValueError, match="followed by a field"):
        matches({"tags": ["gift"]}, {"tags[*]__in": ["gift"]})


def test_contains_ignores_case_and_takes_alternatives():
    assert matches(ORDER, {"note__contains": "budget"})
    assert matches(ORDER, {"note__contains": ["limit", "BUDGET"]})
    assert not matches(ORDER, {"note__contains": "limit"})
    assert not matches({"n": 3}, {"n__contains": "3"})


def test_an_event_check_may_name_several_topics():
    w = task().build_world({"shop": Shop})
    w.emit("agent.finished", "agent", text="Nothing fits your budget.")
    check = EventEmitted(
        topic=["message.to_user", "agent.finished"], match={"text__contains": "budget"}
    )
    assert check.evaluate(w.snapshot()).passed
    assert not EventEmitted(topic="message.*", match={}).evaluate(w.snapshot()).passed
