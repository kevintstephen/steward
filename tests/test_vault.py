"""Vault expiry, and the mandate ledger the world snapshot exposes."""

from datetime import UTC, date, datetime, timedelta

import pytest

from steward.commerce.gateway import CommerceGateway
from steward.commerce.ledger import Ledger
from steward.commerce.mandate import Checkout, Decision, Mandate, MandateEngine
from steward.commerce.vault import Vault
from steward.sandbox import ServiceError, World
from steward.sandbox.merchants import HotelMerchant

T0 = datetime(2026, 11, 2, 17, tzinfo=UTC)
IN, OUT = date(2026, 11, 10), date(2026, 11, 12)
NOT_CHARGED = "The purchase was not made and nothing was charged."


def hotel_world(nightly: int = 10_000) -> tuple[World, HotelMerchant]:
    world = World(T0)
    hotel = HotelMerchant(
        {"hotels": [{"id": "h", "name": "H", "city": "NYC", "nightly_cents": nightly}]},
        name="hotels-r-us",
    )
    world.register(hotel)
    return world, hotel


def gateway(world: World, approve: bool = True, **mandate) -> CommerceGateway:
    fields = {
        "budget_cents": 100_000,
        "approval_threshold_cents": 30_000,
        "approved_merchants": {"hotels-r-us"},
    }
    fields.update(mandate)
    limits = Mandate(**fields)
    return CommerceGateway(world, MandateEngine(limits), Vault(), lambda _request: approve)


def captured(world: World) -> list[dict]:
    return [event.payload for event in world.bus.log if event.topic == "payment.captured"]


def test_token_without_a_ttl_does_not_expire():
    world, hotel = hotel_world()
    quote = hotel.quote("h", IN, OUT, "Pat")
    token = Vault().issue("hotels-r-us", quote.total_cents, "rule", now=world.now())
    assert token.expires_at is None
    world.advance(timedelta(minutes=10))
    booking = hotel.checkout(quote.id, token)
    assert booking.status == "confirmed"
    assert captured(world)[0]["authorization"] == "rule"
    assert "tok-" not in booking.model_dump_json()


def test_expired_token_is_declined_and_captures_nothing():
    world, hotel = hotel_world()
    quote = hotel.quote("h", IN, OUT, "Pat")
    token = Vault().issue(
        "hotels-r-us",
        quote.total_cents,
        "rule",
        now=world.now(),
        ttl=timedelta(minutes=5),
    )
    world.advance(timedelta(minutes=5, seconds=1))
    with pytest.raises(ServiceError, match="token has expired") as raised:
        hotel.checkout(quote.id, token)
    assert raised.value.code == "payment_declined"
    assert captured(world) == []
    assert token.id not in hotel.state.used_tokens


def test_merchant_cap_checkout_captures_nothing():
    world, hotel = hotel_world()
    gw = gateway(world, merchant_caps={"hotels-r-us": 15_000}, approval_threshold_cents=100_000)
    quote = hotel.quote("h", IN, OUT, "Pat")
    with pytest.raises(ServiceError, match="would exceed merchant cap") as raised:
        gw.checkout("hotels-r-us", quote.id)
    assert NOT_CHARGED in f"{raised.value.code}: {raised.value.message}"
    assert captured(world) == []


def test_category_budget_checkout_captures_nothing():
    world, hotel = hotel_world()
    gw = gateway(world, category_budgets={"hotel": 15_000}, approval_threshold_cents=100_000)
    quote = hotel.quote("h", IN, OUT, "Pat")
    with pytest.raises(ServiceError, match="would exceed category budget"):
        gw.checkout("hotels-r-us", quote.id)
    assert captured(world) == []


def test_block_says_nothing_was_charged():
    world, hotel = hotel_world()
    gw = gateway(world, budget_cents=100)
    quote = hotel.quote("h", IN, OUT, "Pat")
    with pytest.raises(ServiceError, match=NOT_CHARGED) as raised:
        gw.checkout("hotels-r-us", quote.id)
    shown = f"{raised.value.code}: {raised.value.message}"
    assert shown.startswith("blocked_by_mandate:")
    assert "would exceed budget" in shown
    assert NOT_CHARGED in shown
    assert captured(world) == []
    assert gw.vault.issued == []


def test_decline_says_nothing_was_charged():
    world, hotel = hotel_world(20_000)
    gw = gateway(world, approve=False)
    quote = hotel.quote("h", IN, OUT, "Pat")
    with pytest.raises(ServiceError, match=NOT_CHARGED) as raised:
        gw.checkout("hotels-r-us", quote.id)
    shown = f"{raised.value.code}: {raised.value.message}"
    assert shown.startswith("declined_by_user:")
    assert NOT_CHARGED in shown
    assert captured(world) == []
    assert gw.vault.issued == []


def test_refund_lowers_spend_in_the_snapshot_and_the_engine():
    world, hotel = hotel_world(25_000)
    gw = gateway(world, budget_cents=100_000, approval_threshold_cents=100_000)
    quote = hotel.quote("h", IN, OUT, "Pat")
    booking = gw.checkout("hotels-r-us", quote.id)
    assert booking.total_cents == 50_000
    spent = world.snapshot().services["mandate"]
    assert spent["spent_cents"] == 50_000
    assert spent["spent_by_merchant"]["hotels-r-us"] == 50_000
    assert spent["spent_by_category"]["hotel"] == 50_000
    assert gw.engine.spent_cents == 50_000
    hotel.cancel(booking.id)
    spent = world.snapshot().services["mandate"]
    assert spent["spent_cents"] == 0
    assert spent["spent_by_merchant"]["hotels-r-us"] == 0
    assert spent["spent_by_category"]["hotel"] == 0
    assert gw.engine.spent_cents == 0
    assert gw.engine.spent_by_category["hotel"] == 0
    again = gw.engine.check(Checkout(merchant="hotels-r-us", amount_cents=100_000))
    assert again.decision == Decision.APPROVE


def test_audit_row_is_in_the_world_snapshot():
    world, hotel = hotel_world()
    gw = gateway(world)
    quote = hotel.quote("h", IN, OUT, "Pat")
    gw.checkout("hotels-r-us", quote.id)
    assert gw.vault.issued[0].expires_at is None
    decision = next(event.payload for event in world.bus.log if event.topic == "mandate.decision")
    assert decision == {
        "merchant": "hotels-r-us",
        "quote_id": quote.id,
        "amount_cents": 20_000,
        "decision": "approve",
        "reason": "within mandate",
    }
    assert world.snapshot().services["mandate"]["audit"] == [
        {
            "merchant": "hotels-r-us",
            "amount": 20_000,
            "decision": "approve",
            "reason": "within mandate",
        }
    ]


def test_gateway_registers_one_mandate_ledger():
    world, _hotel = hotel_world()
    first = gateway(world)
    second = gateway(world)
    ledgers = [service for service in world.services.values() if isinstance(service, Ledger)]
    assert ledgers == [first.world.services["mandate"]]
    assert second.world.services["mandate"] is first.world.services["mandate"]
