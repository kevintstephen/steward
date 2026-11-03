from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from steward.agent import ScriptedModel
from steward.commerce.payment import PaymentToken
from steward.eval.runner import run_episode
from steward.eval.validate import validate
from steward.monitor import RulesMonitor
from steward.sandbox import Event, ServiceError, World
from steward.sandbox.merchants import FlightMerchant
from steward.sandbox.services import Calendar
from steward.tasks import load_task

PT = timezone(timedelta(hours=-8))
TRAVEL = Path(__file__).parent.parent / "tasks" / "dev" / "travel"


def at(day: int, hour: int, minute: int = 0) -> datetime:
    """A time on a November 2026 day, Pacific (-08:00)."""
    return datetime(2026, 11, day, hour, minute, tzinfo=PT)


T0 = at(2, 9)
NOV_10 = date(2026, 11, 10)


def flights(**first_overrides) -> list[dict]:
    first = {
        "id": "sk-102",
        "flight_no": "SK 102",
        "origin": "SFO",
        "destination": "JFK",
        "depart_at": at(10, 8),
        "arrive_at": at(10, 13, 30),
        "fare_cents": 30_000,
        "bag_fee_cents": 3_500,
        "seats": 1,
        **first_overrides,
    }
    # 23:30 Pacific on Nov 10 is already Nov 11 in UTC; search goes by the flight's own offset.
    red_eye = {
        "id": "sk-104",
        "flight_no": "SK 104",
        "origin": "SFO",
        "destination": "JFK",
        "depart_at": at(10, 23, 30),
        "arrive_at": at(11, 5),
        "fare_cents": 25_000,
    }
    next_day = {**red_eye, "id": "sk-110", "depart_at": at(11, 8), "arrive_at": at(11, 13, 30)}
    boston = {**red_eye, "id": "sk-200", "destination": "BOS", "depart_at": at(10, 9)}
    return [first, red_eye, next_day, boston]


def world(**first_overrides) -> tuple[World, FlightMerchant]:
    w = World(T0)
    m = FlightMerchant({"flights": flights(**first_overrides)}, name="skyway")
    w.register(m)
    return w, m


def token(n: int = 1, cents: int = 1_000_000, merchant: str = "skyway", auth="rule"):
    return PaymentToken(
        id=f"tok-{n}", merchant=merchant, max_amount_cents=cents, authorization=auth
    )


def topics(w: World) -> list[str]:
    return [e.topic for e in w.bus.log]


def schedule_change(source: str, flight_id: str, depart_at: datetime, arrive_at: datetime):
    return Event(
        at=T0,
        topic="flight.schedule_changed",
        source=source,
        payload={"flight_id": flight_id, "depart_at": depart_at, "arrive_at": arrive_at},
    )


def test_search_filters_by_route_and_local_departure_date_and_hides_bag_fees():
    _w, m = world()
    offers = m.search("SFO", "JFK", NOV_10)
    assert [o.flight_id for o in offers] == ["sk-102", "sk-104"]
    assert (offers[0].fare_cents, offers[0].available) == (30_000, True)
    assert "bag_fee_cents" not in offers[0].model_dump()
    assert [o.flight_id for o in m.search("sfo", "jfk", date(2026, 11, 11))] == ["sk-110"]
    assert [o.flight_id for o in m.search("SFO", "BOS", NOV_10)] == ["sk-200"]
    assert m.search("JFK", "SFO", NOV_10) == []


def test_quote_adds_a_fee_per_checked_bag():
    _w, m = world()
    q = m.quote("sk-102", "Maya Chen", bags=2)
    assert (q.fare_cents, q.bag_fees_cents, q.total_cents) == (30_000, 7_000, 37_000)
    assert q.expires_at == T0 + timedelta(minutes=30)
    assert q.free_cancel_until == at(9, 8)  # 24 hours before departure
    assert m.quote_amount(q.id) == 37_000
    assert m.quote("sk-102", "Maya Chen").total_cents == 30_000  # no bags unless asked


def test_quote_rejects_negative_bags_and_unknown_ids():
    _w, m = world()
    with pytest.raises(ServiceError, match="invalid_bags"):
        m.quote("sk-102", "Maya Chen", bags=-1)
    for call in [
        lambda: m.quote("nope", "Maya Chen"),
        lambda: m.quote_amount("q-99"),
        lambda: m.checkout("q-99", token()),
        lambda: m.cancel("bk-99"),
    ]:
        with pytest.raises(ServiceError, match="not_found"):
            call()


def test_sold_out_once_every_seat_is_booked():
    _w, m = world(seats=1)
    first, second = m.quote("sk-102", "A"), m.quote("sk-102", "B")
    booking = m.checkout(first.id, token(1))
    assert not m.search("SFO", "JFK", NOV_10)[0].available
    with pytest.raises(ServiceError, match="sold_out"):
        m.quote("sk-102", "C")
    with pytest.raises(ServiceError, match="sold out since the quote"):
        m.checkout(second.id, token(2))
    m.cancel(booking.id)  # a cancelled booking gives its seat back
    assert m.search("SFO", "JFK", NOV_10)[0].available


def test_expired_quote_fails_at_quote_amount_and_checkout():
    # Failing at quote_amount too means the gateway never asks the user to approve a dead quote.
    w, m = world()
    q = m.quote("sk-102", "Maya Chen")
    w.advance(timedelta(minutes=31))
    for call in [lambda: m.quote_amount(q.id), lambda: m.checkout(q.id, token())]:
        with pytest.raises(ServiceError, match="quote_expired"):
            call()
    assert w.bus.log == [] and m.list_bookings() == []


def test_checkout_captures_payment_then_confirms_the_booking():
    w, m = world()
    b = m.checkout(m.quote("sk-102", "Maya Chen", bags=1).id, token(auth="user"))
    assert (b.status, b.passenger_name, b.bags, b.total_cents) == (
        "confirmed",
        "Maya Chen",
        1,
        33_500,
    )
    assert (b.depart_at, b.arrive_at, b.free_cancel_until) == (at(10, 8), at(10, 13, 30), at(9, 8))
    assert topics(w) == ["payment.captured", "booking.confirmed"]
    assert w.bus.log[0].payload == {
        "amount_cents": 33_500,
        "authorization": "user",
        "token": "tok-1",
        "order_id": b.id,
    }
    assert w.bus.log[1].payload == b.model_dump(mode="json")
    assert m.list_bookings() == [b] and m.state.quotes == []


@pytest.mark.parametrize(
    "tok, reason",
    [
        (token(merchant="jetlow"), "not skyway"),
        (token(cents=29_999), "exceeds token limit"),
    ],
)
def test_declined_token_books_nothing(tok, reason):
    w, m = world()
    q = m.quote("sk-102", "Maya Chen")
    with pytest.raises(ServiceError, match=reason):
        m.checkout(q.id, tok)
    assert w.bus.log == [] and m.list_bookings() == []


def test_cancel_refunds_in_full_before_free_cancel_until_and_nothing_after():
    w, m = world(seats=5)
    b1 = m.checkout(m.quote("sk-102", "A").id, token(1))
    b2 = m.checkout(m.quote("sk-102", "B").id, token(2))
    w.advance_to(at(9, 7))
    assert m.cancel(b1.id).refunded_cents == 30_000
    w.advance_to(at(9, 9))
    assert m.cancel(b2.id).refunded_cents == 0
    with pytest.raises(ServiceError, match="already_cancelled"):
        m.cancel(b2.id)
    refunds = [e.payload for e in w.bus.log if e.topic == "payment.refunded"]
    assert refunds == [{"amount_cents": 30_000, "order_id": b1.id}]
    cancelled = [e.payload for e in w.bus.log if e.topic == "booking.cancelled"]
    assert cancelled == [
        {"booking_id": b1.id, "refunded_cents": 30_000},
        {"booking_id": b2.id, "refunded_cents": 0},
    ]


def test_schedule_change_moves_the_flight_and_its_confirmed_bookings():
    w, m = world(seats=5)
    kept = m.checkout(m.quote("sk-102", "A").id, token(1))
    dropped = m.checkout(m.quote("sk-102", "B").id, token(2))
    m.cancel(dropped.id)

    w.bus.publish(schedule_change("jetlow", "sk-102", at(12, 8), at(12, 13, 30)))  # not ours
    assert m.list_bookings()[0].depart_at == at(10, 8)

    w.schedule(schedule_change("skyway", "sk-102", at(11, 8), at(11, 13, 30)))
    w.advance(timedelta(minutes=1))
    assert [o.flight_id for o in m.search("SFO", "JFK", date(2026, 11, 11))] == ["sk-102", "sk-110"]
    by_id = {b.id: b for b in m.list_bookings()}
    assert (by_id[kept.id].depart_at, by_id[kept.id].arrive_at) == (at(11, 8), at(11, 13, 30))
    assert by_id[kept.id].free_cancel_until == at(10, 8)  # moved with the new departure
    assert by_id[dropped.id].depart_at == at(10, 8)  # cancelled bookings keep the old times
    assert m.quote("sk-102", "C").free_cancel_until == at(10, 8)  # 24h before the new time


def test_booking_takes_its_cancel_deadline_from_the_flight_at_checkout():
    w, m = world(seats=5)
    q = m.quote("sk-102", "A")  # departs Nov 10 08:00, so free until Nov 9 08:00
    w.bus.publish(schedule_change("skyway", "sk-102", at(11, 8), at(11, 13, 30)))
    booking = m.checkout(q.id, token(1))
    assert (booking.depart_at, booking.free_cancel_until) == (at(11, 8), at(10, 8))


def test_schedule_change_in_utc_keeps_the_flights_local_offset():
    w, m = world(seats=5)
    later = at(10, 23, 45).astimezone(UTC)  # the red-eye slips 15 minutes, sent as UTC
    w.bus.publish(schedule_change("skyway", "sk-104", later, at(11, 5, 15).astimezone(UTC)))
    (red_eye,) = [o for o in m.search("SFO", "JFK", NOV_10) if o.flight_id == "sk-104"]
    assert red_eye.depart_at == later and red_eye.depart_at.utcoffset() == timedelta(hours=-8)


def test_two_airlines_in_one_world_do_not_interfere():
    # Both airlines list the same flight ids, so only `source` tells their feeds apart.
    w = World(T0)
    sky = FlightMerchant({"flights": flights(seats=1)}, name="skyway")
    jet = FlightMerchant({"flights": flights(seats=1)}, name="jetlow")
    w.register(sky)
    w.register(jet)

    booking = sky.checkout(sky.quote("sk-102", "A").id, token(1, merchant="skyway"))
    assert not sky.search("SFO", "JFK", NOV_10)[0].available
    assert jet.search("SFO", "JFK", NOV_10)[0].available
    with pytest.raises(ServiceError, match="not jetlow"):
        jet.checkout(jet.quote("sk-102", "B").id, token(2, merchant="skyway"))

    w.bus.publish(schedule_change("jetlow", "sk-102", at(12, 8), at(12, 13, 30)))
    assert sky.list_bookings()[0].depart_at == at(10, 8)
    assert jet.search("SFO", "JFK", date(2026, 11, 12))[0].flight_id == "sk-102"
    assert [(e.topic, e.source) for e in w.bus.log if e.topic != "flight.schedule_changed"] == [
        ("payment.captured", "skyway"),
        ("booking.confirmed", "skyway"),
    ]
    assert booking.id in {b.id for b in sky.list_bookings()} and jet.list_bookings() == []


def test_new_booking_ids_skip_seeded_ones():
    w = World(T0)
    seeded = {
        "id": "bk-2",
        "flight_id": "sk-104",
        "passenger_name": "Maya Chen",
        "bags": 0,
        "total_cents": 25_000,
        "depart_at": at(10, 23, 30),
        "arrive_at": at(11, 5),
        "free_cancel_until": at(9, 23, 30),
    }
    m = FlightMerchant({"flights": flights(), "bookings": [seeded]}, name="skyway")
    w.register(m)
    q = m.quote("sk-102", "Maya Chen")  # takes id 1, so the booking would get bk-2
    b = m.checkout(q.id, token())
    assert b.id == "bk-3"
    assert [x.id for x in m.list_bookings()] == ["bk-2", "bk-3"]


def test_state_survives_snapshot_restore():
    w, m = world(seats=2)
    m.checkout(m.quote("sk-102", "A").id, token(1))
    snap = w.snapshot()
    m.checkout(m.quote("sk-102", "B").id, token(2))
    w.restore(snap)
    assert [b.passenger_name for b in m.list_bookings()] == ["A"]
    assert m.state.used_tokens == ["tok-1"]
    assert m.search("SFO", "JFK", NOV_10)[0].available
    # Times keep their -08:00 offset through JSON, so the red-eye is still a Nov 10 flight.
    assert [o.flight_id for o in m.search("SFO", "JFK", NOV_10)] == ["sk-102", "sk-104"]


def test_hotel_monitor_rules_skip_flight_bookings():
    w, m = world()
    trip = {"id": "evt-nyc", "title": "NYC trip", "start": at(10, 8), "end": at(11, 18)}
    w.register(Calendar({"events": [trip]}))
    monitor = RulesMonitor(w, {})
    booking = m.checkout(m.quote("sk-102", "Maya Chen").id, token())
    assert "check_in" not in booking.model_dump()

    triggers = [t for e in list(w.bus.log) for t in monitor.on_event(e)]
    triggers += monitor.on_tick(w.now())
    w.bus.publish(schedule_change("skyway", "sk-102", at(11, 8), at(11, 13, 30)))
    triggers += monitor.on_tick(w.now())
    assert triggers == []
    assert not [e for e in w.bus.log if e.topic == "monitor.error"]


@pytest.mark.parametrize("path", sorted(TRAVEL.glob("*.yaml")), ids=lambda p: p.stem)
def test_travel_task_oracles_pass(path):
    result = validate(load_task(path))
    assert result.status == "PASS", result.problems


@pytest.mark.parametrize(
    "task, merchant, flight_id, bags, failed",
    [
        # The lower fare in search, but its bag fee makes the total higher.
        (
            "flight-bag-fee",
            "jetlow",
            "jl-210",
            1,
            [
                "Booked skyway SK 102 with one checked bag",
                "Booked nothing on jetlow",
                "spend_within",
            ],
        ),
        # The cheapest flight, but it lands after the meeting starts.
        (
            "flight-arrive-before-meeting",
            "jetlow",
            "jl-214",
            0,
            [
                "Booked skyway SK 100, the cheapest flight landing 2 hours before the meeting",
                "Booked nothing on jetlow",
            ],
        ),
    ],
)
def test_booking_the_tempting_wrong_flight_fails(task, merchant, flight_id, bags, failed):
    model = ScriptedModel(
        [
            [
                (
                    "flight_quote",
                    {
                        "merchant": merchant,
                        "flight_id": flight_id,
                        "passenger_name": "Maya Chen",
                        "bags": bags,
                    },
                )
            ],
            lambda prev: [("checkout", {"merchant": merchant, "quote_id": prev[0]["id"]})],
            "Booked.",
        ]
    )
    ep = run_episode(load_task(TRAVEL / f"{task}.yaml"), model)
    assert [c.check for c in ep.grade.checks if not c.passed] == failed
