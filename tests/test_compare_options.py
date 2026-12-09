"""Compare card (propose_options): select then quote. No network."""

from __future__ import annotations

import json
import urllib.request

import pytest
from pydantic import ValidationError
from test_shopping_live import pages, search_client
from test_shopping_search import fixture
from test_wallet import NOW, URL, tool_result, wait, wallet

from steward.commerce.crossmint import FakeCrossmint
from steward.console.chat import ChatSession
from steward.console.server import Console, make_server
from steward.eval.validate import Oracle
from steward.shopping.live.models import https_image_url
from steward.shopping.live.search import parse_shopping as parse_serpapi
from steward.shopping.live.searchapi import parse_shopping as parse_searchapi
from steward.shopping.live.serper import parse_shopping as parse_serper
from steward.shopping.options import OptionCandidate, ProposeOptionsArgs

SOCKS = [
    {
        "option_id": "opt-1",
        "offer_id": "of-bombas",
        "title": "Bombas Merino Calf",
        "merchant": "Bombas",
        "price_cents": 3045,
        "attributes": ["thick", "navy", "M"],
        "url": "https://bombas.example/products/merino-calf",
        "variant_id": "v-m",
        "image_url": "https://cdn.example/bombas.jpg",
        "why": "Thickest cushion",
    },
    {
        "option_id": "opt-2",
        "offer_id": "of-darn",
        "title": "Darn Tough Boot Sock",
        "merchant": "Darn Tough",
        "price_cents": 2800,
        "attributes": ["cushion", "navy"],
        "url": "https://darntough.example/products/boot",
        "variant_id": "v-l",
        "image_url": "https://cdn.example/darn.jpg",
    },
    {
        "option_id": "opt-3",
        "offer_id": "of-uniqlo",
        "title": "Heattech Socks",
        "merchant": "Uniqlo",
        "price_cents": 1490,
        "attributes": ["midweight", "navy"],
        "url": "https://uniqlo.example/products/heattech",
        "image_url": "http://insecure.example/x.jpg",  # stripped
    },
]
PROPOSE = [
    "propose_options",
    {
        "title": "Thick navy socks under boots",
        "summary": "Bombas is thickest; Uniqlo is cheapest.",
        "options": SOCKS,
        "category": "clothing",
    },
]


def options_chat(tmp_path, steps, **kwargs):
    w = wallet()
    fake = FakeCrossmint(total="30.45", store="Bombas")
    reader, _ = pages()
    c = ChatSession(
        "t",
        Oracle(steps).model(),
        w.book,
        clock=lambda: NOW,
        wallet=w,
        crossmint_client=fake,
        search_client=search_client(tmp_path),
        page_reader=reader,
        **kwargs,
    )
    return c, fake


def test_https_image_url_keeps_https_only():
    assert https_image_url("https://cdn.example/a.jpg") == "https://cdn.example/a.jpg"
    assert https_image_url("http://cdn.example/a.jpg") is None
    assert https_image_url({"url": "https://cdn.example/b.jpg"}) == "https://cdn.example/b.jpg"
    assert https_image_url(["https://cdn.example/c.jpg"]) == "https://cdn.example/c.jpg"
    assert https_image_url("javascript:alert(1)") is None


def test_search_parsers_keep_thumbnails():
    serpapi = parse_serpapi(fixture("serpapi_google_shopping.json"))
    assert any(h.listing.image_url and h.listing.image_url.startswith("https://") for h in serpapi)
    serper = parse_serper(fixture("serper_shopping_handmade.json"))
    assert any(h.listing.image_url and h.listing.image_url.startswith("https://") for h in serper)
    searchapi = parse_searchapi(fixture("searchapi_google_shopping_handmade.json"))
    assert any(h.listing.image_url and h.listing.image_url.startswith("https://") for h in searchapi)


def test_propose_options_is_only_on_with_live_search(tmp_path):
    with_search, _ = options_chat(tmp_path, steps=[])
    w = wallet()
    without = ChatSession(
        "t", Oracle([]).model(), w.book, clock=lambda: NOW, wallet=w, crossmint_client=FakeCrossmint()
    )
    assert "propose_options" in with_search.toolbox.tools
    assert "propose_options" not in without.toolbox.tools
    assert "propose_options" in with_search._context()
    assert "Finding things at real stores" in with_search.agent.system
    assert "propose_options" in with_search.agent.system


def test_propose_options_rejects_too_few_or_duplicate_offers(tmp_path):
    c, _ = options_chat(tmp_path, steps=[])
    dup = ProposeOptionsArgs(
        title="Socks",
        options=[
            OptionCandidate.model_validate(SOCKS[0]),
            OptionCandidate.model_validate({**SOCKS[1], "option_id": "opt-1", "offer_id": "of-bombas"}),
        ],
    )
    out = c.toolbox.call("propose_options", dup.model_dump())
    assert out.is_error and "distinct" in out.content.lower()
    with pytest.raises(ValidationError):
        ProposeOptionsArgs.model_validate({"title": "x", "options": [SOCKS[0]]})


def test_selecting_an_option_returns_ids_for_quote_same_turn(tmp_path):
    c, _ = options_chat(tmp_path, steps=[[PROPOSE], "Picked."])
    c.send("I want thick navy socks under boots")
    wait(lambda: c.pending is not None and c.pending.get("kind") == "options")
    pending = c.pending
    assert pending["title"].startswith("Thick navy")
    assert len(pending["options"]) == 3
    assert pending["options"][2]["image_url"] is None  # http stripped
    proposed = [e for e in c.world.bus.log if e.topic == "options.proposed"]
    assert len(proposed) == 1 and proposed[0].payload["id"] == pending["quote_id"]
    assert not c.select_option("opts-99", "opt-1")
    assert c.select_option(pending["quote_id"], "opt-1")
    wait(lambda: c.status == "idle")
    result = tool_result(c, '"status": "selected"')
    assert result["status"] == "selected"
    assert result["offer_id"] == "of-bombas" and result["variant_id"] == "v-m"
    assert "shopping_quote" in result["next"]
    decided = [e.payload for e in c.world.bus.log if e.topic == "options.decided"]
    assert len(decided) == 1 and decided[0]["outcome"] == "selected"
    assert decided[0]["merchant"] == "Bombas" and decided[0]["price_cents"] == 3045
    assert decided[0]["attributes"] == ["thick", "navy", "M"]


def test_declining_options_and_typing_while_open(tmp_path):
    c, _ = options_chat(tmp_path, steps=[[PROPOSE], "Okay, what instead?"])
    c.send("Show me socks")
    wait(lambda: c.pending is not None and c.pending.get("kind") == "options")
    assert c.select_option(c.pending["quote_id"], None)
    wait(lambda: c.status == "idle")
    assert tool_result(c, "declined") == {"status": "declined", "user_said": "Not now"}
    bare = next(e.payload for e in c.world.bus.log if e.topic == "options.decided")
    assert bare["outcome"] == "declined" and bare.get("said", "") == ""

    # Typed decline mirrors offer-card: note in tool result, no second queued turn.
    c2, _ = options_chat(tmp_path, steps=[[PROPOSE], "Searching under $20, including Bombas."])
    c2.send("Show options")
    wait(lambda: c2.pending is not None and c2.pending.get("kind") == "options")
    c2.send("Something under $20, including bombas")
    wait(lambda: c2.status == "idle")
    declined = tool_result(c2, "declined")
    assert declined == {
        "status": "declined",
        "user_said": "Something under $20, including bombas",
    }
    follow = [e for e in c2.world.bus.log if e.topic == "message.from_user"]
    assert any("including bombas" in str(e.payload.get("text")) for e in follow)
    assert c2._queued == []
    # One assistant reply after the decline tool result — not a second turn on the note.
    assistant = [m for m in c2.agent.history if m.get("role") == "assistant"]
    assert len(assistant) == 2  # propose_options call, then final text reply
    assert "Bombas" in str(assistant[-1].get("content"))
    typed = next(e.payload for e in c2.world.bus.log if e.topic == "options.decided")
    assert typed["outcome"] == "declined" and typed["said"] == "Something under $20, including bombas"


def test_options_timeout_is_no_answer(tmp_path):
    c, _ = options_chat(tmp_path, steps=[[PROPOSE], "Timed out."], offer_timeout=0.15)
    c.send("Compare socks")
    wait(lambda: c.status == "idle")
    assert tool_result(c, "no_answer")["status"] == "no_answer"


def test_options_mutex_with_open_offer(tmp_path):
    c, _ = options_chat(
        tmp_path,
        steps=[
            [["real_store_start", {"url": URL, "instructions": "One", "max_total_cents": 2000, "category": "household"}]],
            [["offer_purchase", {"merchant": "crossmint", "quote_id": "run-1"}]],
            "Waiting.",
        ],
    )
    c.send("Buy stickers")
    wait(lambda: c.offer is not None)
    out = c.toolbox.call(
        "propose_options",
        ProposeOptionsArgs(
            title="x",
            options=[
                OptionCandidate.model_validate(SOCKS[0]),
                OptionCandidate.model_validate(SOCKS[1]),
            ],
        ).model_dump(),
    )
    assert out.is_error
    assert any(w in out.content.lower() for w in ("already", "waiting", "pending", "offer", "open"))


def test_follow_up_while_options_open_sorts_after_proposed(tmp_path):
    """#134: same-timestamp follow-ups must not jump above the card."""
    c, _ = options_chat(tmp_path, steps=[[PROPOSE], "Noted."], offer_timeout=2.0)
    c.send("Compare")
    wait(lambda: c.pending is not None and c.pending.get("kind") == "options")
    # Force equal timestamps like the old bug, then send stamps with _sync_clock.
    proposed = next(e for e in c.world.bus.log if e.topic == "options.proposed")
    c.send("Never mind the expensive ones")
    wait(lambda: c.status == "idle")
    events = list(c.world.bus.log)
    i_prop = next(i for i, e in enumerate(events) if e.topic == "options.proposed")
    i_follow = next(
        i
        for i, e in enumerate(events)
        if e.topic == "message.from_user" and "Never mind" in str(e.payload.get("text"))
    )
    assert i_follow > i_prop
    assert events[i_follow].at >= proposed.at


def test_compare_card_over_http(tmp_path):
    import threading

    fake = FakeCrossmint()
    console = Console(
        runs_dir=tmp_path / "runs",
        chat_model=lambda: Oracle([[PROPOSE], "Done."]).model(),
        crossmint_client=lambda: fake,
        search_client=lambda: search_client(tmp_path),
    )
    state = console.chat_start()
    chat_id = state["id"]
    server = make_server(console, port=0)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:

        def post(path, body):
            req = urllib.request.Request(
                base + path,
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json", "Origin": base},
                method="POST",
            )
            with urllib.request.urlopen(req) as res:
                return json.loads(res.read())

        post(f"/api/chat/{chat_id}/message", {"text": "Compare navy socks"})
        wait(lambda: console.chat(chat_id).pending is not None)
        pending = console.chat(chat_id).pending
        assert pending["kind"] == "options"
        post(f"/api/chat/{chat_id}/options/{pending['quote_id']}", {"option_id": "opt-2"})
        wait(lambda: console.chat(chat_id).status == "idle")
        assert tool_result(console.chat(chat_id), "selected")["offer_id"] == "of-darn"
    finally:
        server.shutdown()


def test_page_includes_compare_card_helpers():
    from pathlib import Path

    page = (Path(__file__).resolve().parent.parent / "src/steward/console/index.html").read_text()
    assert "function optionsCard" in page and "selectOption" in page
    assert "options.proposed" in page and "safeImage" in page
    assert "propose_options" in page


# --- Server-side tile facts: sponsored flag and listed price ------------------------------------


def test_listed_reports_search_then_page_facts_without_fetching(tmp_path):
    from test_shopping_live import QUERY, live

    backend, *_ = live(tmp_path)
    assert backend.listed("of-never-seen") is None
    listings = {x.store: x for x in backend.search(QUERY).listings}
    ad, basics = listings["Trail Socks Co"].offer_id, listings["Basics"].offer_id
    assert backend.listed(ad) == {
        "price_cents": 3900,
        "price_from": "search",
        "sponsored": True,
        "store": "Trail Socks Co",
    }
    assert backend.listed(basics)["price_cents"] == 1250
    backend.product(basics)  # the page lists 41 and 42 at $18, 43 at $20
    assert backend.listed(basics, "41")["price_cents"] == 1800
    assert backend.listed(basics, "41")["price_from"] == "page"
    assert backend.listed(basics)["price_from"] == "search"  # variants differ, so the listing


def _tile(offer, option_id, merchant, price):
    return {
        "option_id": option_id,
        "offer_id": offer,
        "title": f"{merchant} socks",
        "merchant": merchant,
        "price_cents": price,
        "attributes": ["navy"],
    }


def test_compare_tiles_take_sponsored_and_price_from_the_server(tmp_path):
    from test_shopping_live import QUERY

    propose = [
        "propose_options",
        {
            "title": "Merino socks",
            "options": [
                _tile("$prev[0].listings[0].offer_id", "opt-1", "Trail Socks Co", 3500),
                _tile("$prev[0].listings[2].offer_id", "opt-2", "Basics", 1250),
                _tile("of-made-up", "opt-3", "Nowhere", 999),
            ],
        },
    ]
    c, _ = options_chat(tmp_path, steps=[[["shopping_search", {"query": QUERY}]], [propose], "?"])
    c.send("merino socks")
    wait(lambda: c.pending is not None and c.pending.get("kind") == "options")
    ad, basics, unknown = c.pending["options"]
    assert ad["sponsored"] is True and ad["price_cents"] == 3900
    assert ad["claimed_price_cents"] == 3500 and ad["price_from"] == "search"
    assert basics["sponsored"] is False and basics["price_cents"] == 1250
    assert "claimed_price_cents" not in basics
    assert unknown["sponsored"] is None and unknown["price_cents"] == 999
    assert unknown["price_from"] is None
    proposed = next(e.payload for e in c.world.bus.log if e.topic == "options.proposed")
    assert proposed["options"][0]["claimed_price_cents"] == 3500  # the replay keeps both
    c.select_option(c.pending["quote_id"], "opt-1")
    wait(lambda: c.status == "idle")
    assert tool_result(c, '"status": "selected"')["price_cents"] == 3900


def test_page_renders_sponsored_badge_and_rules_check():
    from pathlib import Path

    page = (Path(__file__).resolve().parent.parent / "src/steward/console/index.html").read_text()
    assert "o.sponsored === true" in page and '"Sponsored"' in page
    assert "claimed_price_cents" in page
    assert "function rulesCheck" in page and "rulesCheck(p.rules)" in page
