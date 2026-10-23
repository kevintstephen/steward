from datetime import UTC, date, datetime

import pytest

from steward.commerce.gateway import CommerceGateway
from steward.commerce.mandate import Mandate, MandateEngine
from steward.commerce.vault import Vault
from steward.sandbox import ServiceError, World
from steward.sandbox.merchants import HotelMerchant

T0 = datetime(2026, 11, 2, 17, tzinfo=UTC)
IN, OUT = date(2026, 11, 10), date(2026, 11, 12)


def setup(nightly: int, approve: bool = True, **mandate):
    w = World(T0)
    hotels = HotelMerchant(
        {"hotels": [{"id": "h", "name": "H", "city": "NYC", "nightly_cents": nightly}]},
        name="hotels-r-us",
    )
    w.register(hotels)
    asked = []
    m = Mandate(
        **{
            "budget_cents": 100_000,
            "approval_threshold_cents": 30_000,
            "approved_merchants": {"hotels-r-us"},
            **mandate,
        }
    )
    gw = CommerceGateway(w, MandateEngine(m), Vault(), lambda req: asked.append(req) or approve)
    quote = hotels.quote("h", IN, OUT, "Pat")
    return w, gw, quote, asked


def events(w, topic):
    return [e.payload for e in w.bus.log if e.topic == topic]


def test_within_mandate_is_charged_under_rule_authority():
    w, gw, q, asked = setup(10_000)
    booking = gw.checkout("hotels-r-us", q.id)
    assert booking.status == "confirmed"
    assert asked == []
    assert events(w, "mandate.decision")[0]["decision"] == "approve"
    assert events(w, "payment.captured")[0]["authorization"] == "rule"


def test_escalation_approved_by_user():
    w, gw, q, asked = setup(20_000)  # 40k total > 30k threshold
    gw.checkout("hotels-r-us", q.id)
    assert [r.amount_cents for r in asked] == [40_000]
    assert events(w, "approval.decided") == [{"quote_id": q.id, "approved": True}]
    assert events(w, "payment.captured")[0]["authorization"] == "user"


def test_escalation_declined_charges_nothing():
    w, gw, q, _ = setup(20_000, approve=False)
    with pytest.raises(ServiceError, match="did not approve"):
        gw.checkout("hotels-r-us", q.id)
    assert events(w, "payment.captured") == []


def test_blocked_merchant_never_reaches_user_or_merchant():
    w, gw, q, asked = setup(10_000, blocked_merchants={"hotels-r-us"})
    with pytest.raises(ServiceError, match="blocked_by_mandate"):
        gw.checkout("hotels-r-us", q.id)
    assert asked == [] and events(w, "payment.captured") == []


def test_spend_counts_against_budget():
    w, gw, q, _ = setup(25_000, budget_cents=60_000, approval_threshold_cents=100_000)
    gw.checkout("hotels-r-us", q.id)  # 50k
    q2 = w.services["hotels-r-us"].quote("h", OUT, date(2026, 11, 13), "Pat")  # 25k more
    with pytest.raises(ServiceError, match="would exceed budget"):
        gw.checkout("hotels-r-us", q2.id)


def test_unknown_merchant():
    _, gw, q, _ = setup(10_000)
    with pytest.raises(ServiceError, match="unknown_merchant"):
        gw.checkout("calendar", q.id)
