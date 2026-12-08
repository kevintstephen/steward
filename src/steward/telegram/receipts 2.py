"""Purchase receipts for the linked Telegram chat, read from the console chats' own event logs.

Every console chat in this process (the one Telegram talks to and any opened on the console page)
keeps its world's event log in `state()["events"]`. A sandbox purchase there leaves four events:
`offer.presented` (the card), `mandate.decision` (the rules, checked at the Buy click),
`order.placed` (the sandbox store) and `offer.decided` with outcome `bought`. `Receipts.poll()`
reads each chat's new events and returns one receipt per order, built only from those events.

A real-money purchase never gets a receipt: the card must be a sandbox card (`real` is None), the
decision must say `real: false`, and a sandbox store must have placed the order. Chats that exist
when this starts are read from their end, so old purchases are not sent again.
"""

from __future__ import annotations

import os
from typing import Any

from steward.commerce.policy import dollars
from steward.telegram.bot import escape

RECEIPTS_VAR = "STEWARD_TELEGRAM_RECEIPTS"
OFF = ("0", "false", "off", "no")


def receipts_on() -> bool:
    """On unless `STEWARD_TELEGRAM_RECEIPTS` is 0 (or false, off, no)."""
    return os.environ.get(RECEIPTS_VAR, "").strip().lower() not in OFF


class Receipts:
    """Reads the console's chats for sandbox purchases; each order's receipt is returned once."""

    def __init__(self, console: Any) -> None:
        self.console = console
        self._cursors: dict[str, int] = {}
        self._sent: set[tuple[str, str]] = set()  # (console chat, order id): ids repeat per chat
        for chat_id, chat in self._chats():
            self._cursors[chat_id] = len(chat.state().get("events") or [])

    def _chats(self) -> list[tuple[str, Any]]:
        return list((getattr(self.console, "chats", None) or {}).items())

    def poll(self) -> list[str]:
        """The receipts (Telegram HTML) for purchases since the last poll."""
        out: list[str] = []
        for chat_id, chat in self._chats():
            events = chat.state().get("events") or []
            start = self._cursors.get(chat_id, 0)
            self._cursors[chat_id] = len(events)
            for i in range(start, len(events)):
                event = events[i]
                if event.get("topic") != "offer.decided":
                    continue
                text = self._receipt(chat_id, events[: i + 1], event.get("payload") or {})
                if text:
                    out.append(text)
        return out

    def _receipt(self, chat_id: str, events: list[dict[str, Any]], decided: dict[str, Any]) -> str:
        order_id = str(decided.get("order_id") or "")
        if decided.get("outcome") != "bought" or decided.get("real") is not False or not order_id:
            return ""
        if (chat_id, order_id) in self._sent:
            return ""
        offer = _last(events, "offer.presented", id=decided.get("id"))
        placed = _last(events, "order.placed", order_id=order_id)
        if offer is None or placed is None or offer.get("real") is not None:
            return ""  # not a sandbox card and a sandbox order: never a real-money receipt
        self._sent.add((chat_id, order_id))
        mandate = _last(events, "mandate.decision", quote_id=offer.get("quote_id"))
        return receipt_text(offer, decided, mandate)


def _last(events: list[dict[str, Any]], topic: str, **match: Any) -> dict[str, Any] | None:
    """The payload of the latest event with this topic whose fields match."""
    for event in reversed(events):
        payload = event.get("payload") or {}
        if event.get("topic") == topic and all(payload.get(k) == v for k, v in match.items()):
            return payload
    return None


def receipt_text(
    offer: dict[str, Any], decided: dict[str, Any], mandate: dict[str, Any] | None
) -> str:
    """One receipt: what, the total, the store and order, the budget, and what the rules said."""
    charged = decided.get("total_cents")
    total = int(charged if charged is not None else offer.get("total_cents", 0))
    title = str(offer.get("title") or "your item")
    detail = f" ({offer['detail']})" if offer.get("detail") else ""
    store = f" at {offer['store']}" if offer.get("store") else ""
    first = f"Bought {title}{detail} for {dollars(total)}{store}. Order {decided['order_id']}."
    authority: list[str] = []
    budget, left = offer.get("budget_cents"), offer.get("budget_left_cents")
    if budget is not None and left is not None and total <= int(left):
        category = f" {offer['category']}" if offer.get("category") else ""
        period = f" {offer['budget_period']}" if offer.get("budget_period") else ""
        authority.append(
            f"Within your {dollars(int(budget))}{category} budget{period}: "
            f"{dollars(int(left) - total)} left."
        )
    decision = (mandate or {}).get("decision")
    reason = str((mandate or {}).get("reason") or "").strip()
    if decision == "approve":
        authority.append("My rules checked at the Buy click and allowed it.")
    elif decision == "escalate":
        why = f" ({reason})" if reason else ""
        authority.append(f"My rules checked at the Buy click{why}, so your Buy approved it.")
    lines = [first] + ([" ".join(authority)] if authority else [])
    return escape("\n".join(lines))
