"""Telegram receipts and /bench, with the fake bot and scripted models (no network, no cost)."""

from __future__ import annotations

import json
import time
from typing import Any

from test_telegram import (
    ALEX,
    BUY_STEPS,
    STRANGER,
    card,
    linked,
    make,
    message,
    open_offer,
    tap,
    until,
)

from steward.telegram.bench import bench_text
from steward.telegram.bridge import COMMANDS, HELP, PRIVATE
from steward.telegram.receipts import Receipts, receipt_text

JACKET_RECEIPT = (
    "Bought Ultra Light Down Jacket (Black, size M) for $84.14 at Uniqlo (sandbox). Order ap-2.\n"
    "Within your $200.00 clothing budget this month: $115.86 left. My rules checked at the Buy "
    "click (above approval threshold: $84.14 of clothing, over $50.00), so your Buy approved it."
)
COFFEE_RECEIPT = (
    "Bought Foglifter Dark Roast 2 lb for $33.86 at bigbox.example. Order bb-7.\n"
    "Within your $1,000.00 groceries budget: $866.14 left. My rules checked at the Buy click and "
    "allowed it."
)


def receipts(bot) -> list[str]:
    return [t for t in bot.texts() if t.startswith("Bought ")]


def buy_on_the_page(console) -> str:
    """A purchase in a console chat of its own, as the console page makes one."""
    cid = str(console.chat_start()["id"])
    console.chat_message(cid, {"text": "Buy me a jacket"})
    chat = console.chat(cid)
    deadline = time.monotonic() + 10
    while chat.offer is None:
        assert time.monotonic() < deadline, "no offer"
        time.sleep(0.01)
    console.chat_offer(cid, "offer-1", {"buy": True})
    return cid


# --- Receipts ---------------------------------------------------------------------------------


def test_buy_in_telegram_sends_one_receipt_with_the_authority_line(tmp_path):
    bridge, bot, _console, _chat, _ = open_offer(tmp_path)
    offer = card(bot, "Buy")
    bridge.handle_update(tap(ALEX, bot.button(offer, "Buy"), offer["id"]))
    until(bridge, lambda: receipts(bot))
    for _ in range(3):
        bridge.tick()
    (receipt,) = receipts(bot)
    assert receipt == JACKET_RECEIPT
    # The card's own outcome is edited in first; the receipt is a message of its own.
    assert any("Bought." in e["text"] for e in bot.edits)


def test_a_purchase_on_the_console_page_reaches_the_linked_chat(tmp_path):
    bridge, bot, console = linked(tmp_path, BUY_STEPS)
    cid = buy_on_the_page(console)
    assert cid != bridge.console_chat
    until(bridge, lambda: receipts(bot))
    for _ in range(3):
        bridge.tick()
    assert receipts(bot) == [JACKET_RECEIPT]


def test_not_now_sends_no_receipt(tmp_path):
    bridge, bot, _console, chat, _ = open_offer(tmp_path)
    offer = card(bot, "Not now")
    bridge.handle_update(tap(ALEX, bot.button(offer, "Not now"), offer["id"]))
    until(bridge, lambda: chat.status == "idle")
    bridge.tick()
    assert receipts(bot) == []


def test_receipts_can_be_turned_off(tmp_path, monkeypatch):
    monkeypatch.setenv("STEWARD_TELEGRAM_RECEIPTS", "0")
    bridge, bot, console = linked(tmp_path, BUY_STEPS)
    assert bridge.receipts is None
    chat = console.chat(buy_on_the_page(console))
    until(bridge, lambda: chat.status == "idle")
    bridge.tick()
    assert receipts(bot) == []


def test_an_order_made_while_unlinked_is_never_sent_later(tmp_path):
    bridge, bot, console = make(tmp_path, BUY_STEPS)
    chat = console.chat(buy_on_the_page(console))
    until(bridge, lambda: chat.status == "idle")
    bridge.tick()  # unlinked: read, not sent
    code = bridge.link_url().split("start=")[1]
    bridge.handle_update(message(ALEX, f"/start {code}"))
    bridge.tick()
    assert receipts(bot) == []


class StubChat:
    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events

    def state(self) -> dict[str, Any]:
        return {"events": list(self.events)}


class StubConsole:
    def __init__(self, **chats: StubChat) -> None:
        self.chats = dict(chats)


def ev(topic: str, **payload: Any) -> dict[str, Any]:
    return {"topic": topic, "payload": payload}


def purchase(
    offer_real: bool | None = None, decided_real: Any = False, placed: bool = True
) -> list[dict[str, Any]]:
    events = [
        ev(
            "offer.presented",
            id="offer-1",
            quote_id="q-1",
            title="Foglifter Dark Roast 2 lb",
            store="bigbox.example",
            total_cents=3386,
            category="groceries",
            budget_cents=100_000,
            budget_left_cents=90_000,
            real=offer_real,
        ),
        ev("mandate.decision", quote_id="q-1", decision="approve", reason="within your rules"),
    ]
    if placed:
        events.append(ev("order.placed", order_id="bb-7", total_cents=3386))
    events.append(
        ev(
            "offer.decided",
            id="offer-1",
            outcome="bought",
            order_id="bb-7",
            total_cents=3386,
            real=decided_real,
        )
    )
    return events


def test_a_sandbox_purchase_gets_one_receipt_per_order():
    chat = StubChat([])
    watcher = Receipts(StubConsole(c1=chat))
    chat.events += purchase()
    assert watcher.poll() == [COFFEE_RECEIPT]
    chat.events.append(chat.events[-1])  # the same order decided again: no second receipt
    assert watcher.poll() == [] and watcher.poll() == []


def test_never_a_receipt_for_real_money_or_without_a_sandbox_order():
    for events in (
        purchase(offer_real=True, decided_real=True),  # a real store, real money
        purchase(offer_real=False, decided_real=False),  # a real store's card, in any state
        purchase(decided_real=True),
        purchase(decided_real=None),  # unsaid counts as not sandbox
        purchase(placed=False),  # no sandbox store placed it
    ):
        chat = StubChat([])
        watcher = Receipts(StubConsole(c1=chat))
        chat.events += events
        assert watcher.poll() == []


def test_purchases_from_before_the_bridge_started_are_not_sent():
    watcher = Receipts(StubConsole(c1=StubChat(purchase())))
    assert watcher.poll() == []


def test_the_same_order_id_in_two_chats_is_two_receipts():
    a, b = StubChat([]), StubChat([])
    watcher = Receipts(StubConsole(a=a, b=b))
    a.events += purchase()
    b.events += purchase()
    assert len(watcher.poll()) == 2


def test_a_receipt_says_only_what_the_events_carry():
    offer = {"title": "Socks <3", "store": "Shop & Co", "total_cents": 1200}
    text = receipt_text(offer, {"order_id": "o-1", "total_cents": 1200}, None)
    assert text == "Bought Socks &lt;3 for $12.00 at Shop &amp; Co. Order o-1."


# --- /bench -----------------------------------------------------------------------------------


def row(label: str, success: float, split: str = "dev", **extra: Any) -> dict[str, Any]:
    return {
        "split": split,
        "label": label,
        "by": "overall",
        "group": "all",
        "tasks": 49,
        "episodes": 147,
        "success": success,
        "success_ci": [success - 0.05, min(1.0, success + 0.03)],
        "cost_per_episode_usd": 0.0261,
        **extra,
    }


def board(tmp_path, entries: list[Any]) -> Any:
    path = tmp_path / "leaderboard.json"
    path.write_text(json.dumps({"sources": [], "definitions": [], "entries": entries}))
    return path


def test_bench_lists_the_top_five_best_first(tmp_path):
    entries = [row(f"model-{n}", n / 10) for n in range(1, 7)]
    entries.append(row("model-6", 0.42, split="test"))
    entries.append({**row("model-1", 0.99), "by": "family", "group": "A1"})  # not overall
    entries.append(row("oracle", 1.0))  # a calibration agent, not a model
    path = board(tmp_path, entries)
    text = bench_text(path, url="")
    lines = text.splitlines()
    assert lines[0] == "<b>CommerceBench top 5</b> (dev: 49 tasks, 147 runs per model)"
    assert lines[1] == "1. model-6: 60% [55%, 63%], $0.026 per task run, test 42%"
    assert [line.split(":")[0] for line in lines[1:6]] == [
        f"{n}. model-{7 - n}" for n in range(1, 6)
    ]
    assert lines[-1] == f"Full board: {path}"


def test_bench_tolerates_new_and_missing_fields(tmp_path):
    sparse = {"split": "dev", "label": "tiny", "by": "overall", "success": 0.5}
    extra = row("rich", 0.9, judge_score=4.2, notes={"any": "thing"})
    path = board(tmp_path, [sparse, extra, "not a row", {"by": "overall"}])
    text = bench_text(path, url="https://example.org/board")
    assert "1. rich: 90%" in text and "2. tiny: 50%" in text
    assert "(dev split)" in text and text.endswith("Full board: https://example.org/board")


def test_bench_url_comes_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("STEWARD_BENCH_URL", "https://example.org/lb")
    assert bench_text(board(tmp_path, [row("m", 0.9)])).endswith(
        "Full board: https://example.org/lb"
    )


def test_bench_without_a_file_says_so(tmp_path):
    missing = bench_text(tmp_path / "leaderboard.json", url="")
    assert missing.startswith("No CommerceBench results here yet") and "missing" in missing
    (tmp_path / "bad.json").write_text("{not json")
    assert "couldn't be read" in bench_text(tmp_path / "bad.json", url="")
    assert "no results yet" in bench_text(board(tmp_path, []), url="")


def test_bench_is_a_command_for_the_linked_chat_only(tmp_path):
    bridge, bot, _ = linked(tmp_path, bench_path=board(tmp_path, [row("m", 0.9)]))
    assert ("bench" in [c for c, _ in COMMANDS]) and "/bench" in HELP
    bridge.handle_update(message(ALEX, "/bench"))
    assert bot.texts()[-1].startswith("<b>CommerceBench top 1</b>")
    bridge.handle_update(message(STRANGER, "/bench"))
    assert bot.texts(STRANGER) == [PRIVATE]


def test_set_my_commands_lists_bench(tmp_path):
    bridge, bot, _ = make(tmp_path)
    listed: list[Any] = []
    bot.set_my_commands = listed.append  # type: ignore[method-assign]
    bridge.start()
    bridge.stop()
    assert "bench" in [c for c, _ in listed[0]]
