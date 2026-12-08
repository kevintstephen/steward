"""Real hotel rates in the console chat: opt-in only, offered on a card, bought only by the Buy
click, and booked in the sandbox. Without the opt-in the chat is exactly as before.

No network: LiteAPI answers from tests/fixtures/liteapi/ (see test_integrations.py)."""

from __future__ import annotations

import json

import pytest
from test_chat import NOW, chat_with, offer_then, payments, tool_result
from test_integrations import KEY, STORE, lite, no_network  # noqa: F401 - pytest fixtures

from steward.commerce.rules_book import RulesBook
from steward.commerce.store import MemoryStore
from steward.console.chat import CHAT_PROMPT
from steward.integrations.hotels import LiveHotelMerchant

STAY = {"check_in": "2026-12-11", "check_out": "2026-12-13"}
SEARCH = ["hotel_search", {"merchant": STORE, "city": "Boston, MA", **STAY}]
QUOTE = [
    "hotel_quote",
    {"merchant": STORE, "hotel_id": "lite-bos-harbor", "guest_name": "Guest", **STAY},
]
OFFER = ["offer_purchase", {"merchant": STORE, "quote_id": "q-1", "why": "$240.35 a night"}]
HOTEL_STEPS = [[SEARCH], [QUOTE], [OFFER], "Done."]
HARBOR_TOTAL = 41_800 + 6_270


@pytest.fixture
def live(lite, monkeypatch):  # noqa: F811
    monkeypatch.setenv("STEWARD_LIVE_HOTELS", "liteapi")
    return lite


def shape(chat) -> tuple[str, str, list[str]]:
    """Everything the model and the page see before the first message."""
    return (
        chat.agent.system,
        json.dumps(chat.toolbox.schemas(), sort_keys=True),
        list(chat.world.services),
    )


def test_without_the_opt_in_the_chat_is_unchanged(monkeypatch):
    before = shape(chat_with(["Hi."]))
    assert before[0] == CHAT_PROMPT and STORE not in before[2]
    assert not any(name.startswith("hotel_") for name in chat_with(["Hi."]).toolbox.tools)
    monkeypatch.setenv("LITEAPI_KEY", KEY)  # a key alone
    assert shape(chat_with(["Hi."])) == before
    monkeypatch.delenv("LITEAPI_KEY")
    monkeypatch.setenv("STEWARD_LIVE_HOTELS", "liteapi")  # the opt-in without a key
    assert shape(chat_with(["Hi."])) == before


def test_opted_in_the_chat_can_search_and_quote_real_rates_but_not_check_out(live):
    chat = chat_with(["Hi."])
    assert isinstance(chat.hotels, LiveHotelMerchant) and STORE in chat.world.services
    assert chat.agent.system.startswith(CHAT_PROMPT)
    assert f"merchant {STORE}" in chat.agent.system and "simulated" in chat.agent.system
    assert {"hotel_search", "hotel_quote", "offer_purchase"} <= set(chat.toolbox.tools)
    assert "checkout" not in chat.toolbox.tools
    assert live.sent == []  # nothing is asked until the agent searches


def test_the_card_shows_the_stay_and_buy_books_it_in_the_sandbox(live):
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    chat = chat_with(HOTEL_STEPS, book)
    offer = offer_then(chat, "Find me a hotel in Boston Fri to Sun under $250 a night", buy=True)
    assert offer.store == "LiteAPI hotels (real rates, simulated booking)"
    assert offer.title == "Harborview Inn" and offer.total_cents == HARBOR_TOTAL
    assert offer.detail.startswith("Boston, MA · Fri Dec 11 to Sun Dec 13 · 2 nights")
    assert "Free cancellation until Wed Dec 9" in offer.detail and "simulated" in offer.detail
    assert [line["amount_cents"] for line in offer.lines] == [41_800, 6_270]
    assert offer.category == "hotels" and offer.real is None and offer.ship_to == ""
    # The agent saw dollars and the terms in words.
    quoted = tool_result(chat, '"cancellation"')
    assert quoted["total"] == "$480.70" and quoted["cancellation"].startswith("Free cancellation")
    # Bought on the click, in the sandbox: a sandbox payment and a sandbox booking.
    assert [p["amount_cents"] for p in payments(chat)] == [HARBOR_TOTAL]
    (booking,) = chat.hotels.state.bookings
    assert booking.total_cents == HARBOR_TOTAL and booking.hotel_id == "lite-bos-harbor"
    assert len(live.rate_requests()) == 1  # the search; checkout never calls LiteAPI
    spent = book.view()["spending"]  # one row per card line, against the hotels budget
    assert {(r["merchant"], r["category"], r["real"]) for r in spent} == {(STORE, "hotels", False)}
    assert sum(r["amount_cents"] for r in spent) == HARBOR_TOTAL


def test_not_now_books_and_charges_nothing(live):
    chat = chat_with(HOTEL_STEPS)
    offer_then(chat, "A hotel in Boston this weekend", buy=False)
    assert payments(chat) == [] and chat.hotels.state.bookings == []
