from datetime import UTC, datetime, timedelta

import pytest

from steward.sandbox import Event, ServiceError, World
from steward.sandbox.services import Calendar

T0 = datetime(2026, 11, 2, 9, tzinfo=UTC)


def at(days: float) -> datetime:
    return T0 + timedelta(days=days)


def world() -> tuple[World, Calendar]:
    w = World(T0)
    cal = Calendar(
        {
            "events": [
                {"id": "evt-1", "title": "NYC client trip", "start": at(8), "end": at(11)},
                {"id": "standup", "title": "Standup", "start": at(1), "end": at(1.02)},
            ]
        }
    )
    w.register(cal)
    return w, cal


def test_list_and_search():
    _w, cal = world()
    assert [e.id for e in cal.list_events(T0, at(30))] == ["standup", "evt-1"]
    assert [e.id for e in cal.list_events(at(9), at(10))] == ["evt-1"]  # overlap, not contain
    assert [e.id for e in cal.search("nyc")] == ["evt-1"]


def test_create_skips_seeded_ids_and_emits():
    w, cal = world()
    e = cal.create_event("Dinner", at(2), at(2.1), location="Nobu")
    assert e.id == "evt-2"
    assert cal.get_event("evt-2").location == "Nobu"
    assert [ev.topic for ev in w.bus.log] == ["calendar.event_created"]


def test_update_and_delete_go_through_events():
    w, cal = world()
    cal.update_event("evt-1", start=at(9), end=at(12))
    assert cal.get_event("evt-1").start == at(9)
    cal.delete_event("standup")
    assert [e.id for e in cal.list_events(T0, at(30))] == ["evt-1"]
    assert [ev.topic for ev in w.bus.log] == ["calendar.event_updated", "calendar.event_deleted"]


def test_invalid_updates_rejected_before_logging():
    w, cal = world()
    with pytest.raises(ServiceError, match="invalid_event"):
        cal.update_event("evt-1", end=at(7))
    with pytest.raises(ServiceError, match="invalid_field"):
        cal.update_event("evt-1", id="hijack")
    with pytest.raises(ServiceError, match="not_found"):
        cal.delete_event("nope")
    assert w.bus.log == []


def test_scripted_trip_move_applies_at_its_time():
    w, cal = world()
    w.schedule(
        Event(
            at=at(3),
            topic="calendar.event_updated",
            source="calendar",
            payload={"id": "evt-1", "start": at(15).isoformat(), "end": at(18).isoformat()},
        )
    )
    w.advance(timedelta(days=2))
    assert cal.get_event("evt-1").start == at(8)
    w.advance(timedelta(days=2))
    assert cal.get_event("evt-1").start == at(15)
