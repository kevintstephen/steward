from datetime import UTC, date, datetime, timedelta

import pytest

from steward.commerce.payment import PaymentToken
from steward.sandbox import Event, ServiceError, World
from steward.sandbox.merchants import HotelMerchant

T0 = datetime(2026, 11, 2, 17, tzinfo=UTC)  # 12:00 in New York
IN, OUT = date(2026, 11, 10), date(2026, 11, 13)


def world(**hotel_overrides) -> tuple[World, HotelMerchant]:
    w = World(T0)
    hotel = {
        "id": "arbor",
        "name": "The Midtown Arbor",
        "city": "NYC",
        "nightly_cents": 30_000,
        "rooms": 1,
        **hotel_overrides,
    }
    other = {"id": "inn", "name": "Budget Inn", "city": "NYC", "nightly_cents": 15_000}
    m = HotelMerchant({"hotels": [other, hotel]}, name="hotels-r-us")
    w.register(m)
    return w, m


def token(n: int = 1, cents: int = 1_000_000, merchant: str = "hotels-r-us", auth="rule"):
    return PaymentToken(
        id=f"tok-{n}", merchant=merchant, max_amount_cents=cents, authorization=auth
    )


def topics(w: World) -> list[str]:
    return [e.topic for e in w.bus.log]


def test_search_lists_city_in_listing_order_with_availability():
    _w, m = world()
    offers = m.search("nyc", IN, OUT)
    assert [o.hotel_id for o in offers] == ["inn", "arbor"]
    assert all(o.available for o in offers)
    assert m.search("Boston", IN, OUT) == []
    with pytest.raises(ServiceError, match="invalid_dates"):
        m.search("NYC", OUT, IN)


def test_quote_reveals_fees_and_tax_hidden_from_search():
    _w, m = world(fee_cents_per_night=4_000, tax_bps=1_000)
    assert m.search("NYC", IN, OUT)[1].nightly_cents == 30_000
    q = m.quote("arbor", IN, OUT, "Maya Chen")
    assert (q.nights, q.room_cents, q.fees_cents) == (3, 90_000, 12_000)
    assert q.tax_cents == 10_200
    assert q.total_cents == 112_200


def test_book_captures_payment_and_confirms():
    w, m = world()
    q = m.quote("arbor", IN, OUT, "Maya Chen")
    b = m.checkout(q.id, token(auth="user"))
    assert b.status == "confirmed" and b.total_cents == 90_000
    assert topics(w) == ["payment.captured", "booking.confirmed"]
    paid = w.bus.log[0].payload
    assert paid == {
        "amount_cents": 90_000,
        "authorization": "user",
        "token": "tok-1",
        "order_id": b.id,
    }
    # The room is now taken for those nights, but not for later ones.
    assert not m.search("NYC", IN, OUT)[1].available
    assert m.search("NYC", OUT, OUT + timedelta(days=1))[1].available


@pytest.mark.parametrize(
    "tok, reason",
    [
        (token(merchant="other-shop"), "not hotels-r-us"),
        (token(cents=50_000), "exceeds token limit"),
    ],
)
def test_bad_tokens_are_declined_without_charging(tok, reason):
    w, m = world()
    q = m.quote("arbor", IN, OUT, "Maya Chen")
    with pytest.raises(ServiceError, match=reason):
        m.checkout(q.id, tok)
    assert topics(w) == []
    assert m.state.bookings == []


def test_tokens_are_single_use():
    _w, m = world(rooms=5)
    m.checkout(m.quote("arbor", IN, OUT, "A").id, token(1))
    with pytest.raises(ServiceError, match="already been used"):
        m.checkout(m.quote("arbor", IN, OUT, "B").id, token(1))


def test_quote_expires():
    w, m = world()
    q = m.quote("arbor", IN, OUT, "Maya Chen")
    w.advance(timedelta(minutes=31))
    with pytest.raises(ServiceError, match="quote_expired"):
        m.checkout(q.id, token())


def test_quote_locks_price_but_feed_changes_new_quotes():
    w, m = world()
    q = m.quote("arbor", IN, OUT, "Maya Chen")
    w.emit("price.changed", "hotels-r-us", hotel_id="arbor", nightly_cents=25_000)
    w.emit("price.changed", "someone-else", hotel_id="arbor", nightly_cents=1)  # ignored
    assert m.checkout(q.id, token(1)).total_cents == 90_000
    w2, m2 = world(rooms=2)
    w2.emit("price.changed", "hotels-r-us", hotel_id="arbor", nightly_cents=25_000)
    assert m2.quote("arbor", IN, OUT, "Maya Chen").total_cents == 75_000


def test_scheduled_sell_out_blocks_quote_and_pending_booking():
    w, m = world(rooms=3)
    q = m.quote("arbor", IN, OUT, "Maya Chen")
    w.schedule(
        Event(
            at=T0 + timedelta(minutes=5),
            topic="inventory.changed",
            source="hotels-r-us",
            payload={"hotel_id": "arbor", "rooms": 0},
        )
    )
    w.advance(timedelta(minutes=10))
    assert not m.search("NYC", IN, OUT)[1].available
    with pytest.raises(ServiceError, match="sold out since the quote"):
        m.checkout(q.id, token())
    with pytest.raises(ServiceError, match="sold_out"):
        m.quote("arbor", IN, OUT, "Maya Chen")


def test_cancel_refunds_only_inside_free_window():
    # Check-in is 15:00 New York on Nov 10 = 20:00 UTC; free cancellation until 24h before.
    w, m = world(rooms=5)
    b1 = m.checkout(m.quote("arbor", IN, OUT, "A").id, token(1))
    b2 = m.checkout(m.quote("arbor", IN, OUT, "B").id, token(2))
    assert b1.free_cancel_until == datetime(2026, 11, 9, 20, tzinfo=UTC)

    w.advance_to(datetime(2026, 11, 9, 19, tzinfo=UTC))
    assert m.cancel(b1.id).refunded_cents == 90_000
    w.advance_to(datetime(2026, 11, 9, 21, tzinfo=UTC))
    assert m.cancel(b2.id).refunded_cents == 0
    with pytest.raises(ServiceError, match="already_cancelled"):
        m.cancel(b2.id)
    refunds = [e.payload for e in w.bus.log if e.topic == "payment.refunded"]
    assert refunds == [{"amount_cents": 90_000, "order_id": b1.id}]


def test_unknown_ids():
    _w, m = world()
    for call in [
        lambda: m.get_hotel("nope"),
        lambda: m.quote("nope", IN, OUT, "A"),
        lambda: m.checkout("q-99", token()),
        lambda: m.cancel("bk-99"),
    ]:
        with pytest.raises(ServiceError, match="not_found"):
            call()


def test_state_survives_snapshot_restore():
    w, m = world(rooms=2)
    m.checkout(m.quote("arbor", IN, OUT, "A").id, token(1))
    snap = w.snapshot()
    m.checkout(m.quote("arbor", IN, OUT, "B").id, token(2))
    w.restore(snap)
    assert len(m.list_bookings()) == 1
    assert m.state.used_tokens == ["tok-1"]
    assert m.search("NYC", IN, OUT)[1].available
