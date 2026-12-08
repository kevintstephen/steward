"""Shopping rules (docs/shopping-design.md §10, S9).

order_price_drop: an item the user bought now sells for less while the store's price adjustment
window is still open. The refund comes from the store's own `price_adjustment_due`, which works it
out the way a claim would (net of earlier adjustments and returns) without changing anything.
Refunds under `MIN_SAVING_CENTS` are not worth interrupting the user for.

delivery_delayed: a store announced (`delivery.delayed`) that an order not yet delivered will
arrive later than promised. Asked while the order can still be cancelled; after it ships the agent
can only tell the user. Only stores that track delivery on the order (`Order.delivers_at`, the
shopping stores) count: food tracks its own deliveries and has no cancel.

order_wrong_item: a delivered order brought a different variant than the one ordered
(`order.wrong_item`), and nothing from it has been returned yet.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import ClassVar

from steward.monitor.rules import Finding, Rule, register
from steward.sandbox.orders import Order
from steward.sandbox.world import ServiceError
from steward.shopping.store import HANDLING_TIME


@register
class OrderPriceDrop(Rule):
    name = "order_price_drop"
    topics = ("price.", "order.", "payment.", "return.")
    MIN_SAVING_CENTS: ClassVar[int] = 1000

    def check(self) -> list[Finding]:
        findings = []
        for store in self.offering("price_adjustment_due"):
            for order in store.list_orders():  # type: ignore[attr-defined]
                due = store.price_adjustment_due(order.id)  # type: ignore[attr-defined]
                if due < self.MIN_SAVING_CENTS:
                    continue
                item = order.items[0]
                text = (
                    f"{item.name} in order {order.id} from {store.name} now sells for less than "
                    f"the user paid. A price adjustment (shopping_price_adjustment) would refund "
                    f"{_dollars(due)}"
                )
                closes = _adjustment_closes(store, order)
                text += f" if claimed by {closes.isoformat()}." if closes else "."
                findings.append(Finding((store.name, order.id, due), text))
        return findings


@register
class DeliveryDelayed(Rule):
    name = "delivery_delayed"
    topics = ("delivery.", "order.")

    def check(self) -> list[Finding]:
        latest: dict[tuple[str, str], str] = {}
        for event in self.world.bus.log:
            if event.topic == "delivery.delayed":
                latest[(event.source, event.payload["order_id"])] = event.payload["window_end"]
        findings = []
        for (source, order_id), window_end in latest.items():
            store = self.world.services.get(source)
            if store is None or not callable(getattr(store, "get_order", None)):
                continue
            try:
                order = store.get_order(order_id)  # type: ignore[attr-defined]
            except ServiceError:
                continue
            if order.delivers_at is None:
                continue
            if order.status == "placed":
                text = (
                    f"Order {order_id} from {source} will now arrive by {window_end}, later than "
                    f"promised. It hasn't shipped, so it can still be cancelled until "
                    f"{order.ships_at.isoformat()}."
                )
                findings.append(Finding((source, order_id, window_end), text))
            elif order.status == "shipped":
                text = (
                    f"Order {order_id} from {source} will now arrive by {window_end}, later than "
                    f"promised. It has already shipped, so it can't be cancelled."
                )
                findings.append(Finding((source, order_id, window_end), text, action="notify"))
        return findings


@register
class OrderWrongItem(Rule):
    name = "order_wrong_item"
    topics = ("order.", "return.")

    def check(self) -> list[Finding]:
        findings = []
        for event in self.world.bus.log:
            if event.topic != "order.wrong_item":
                continue
            store = self.world.services.get(event.source)
            try:
                order = store.get_order(event.payload["order_id"])  # type: ignore[union-attr]
            except (AttributeError, ServiceError):
                continue
            if order.status != "delivered":
                continue
            p = event.payload
            text = (
                f"Order {order.id} from {event.source} arrived with variant "
                f"{p['delivered_variant_id']!r} instead of the {p['variant_id']!r} ordered "
                f"(item {p['sku']}). If the store's return policy allows, it can go back through "
                f"shopping_return."
            )
            findings.append(Finding((event.source, order.id, p["sku"]), text))
        return findings


def _adjustment_closes(store: object, order: Order) -> datetime | None:
    """When the store's price adjustment window for `order` closes, if the item names its offer."""
    item = order.items[0]
    offer_id = item.offer_id or item.sku.partition(":")[0]
    try:
        days = store.product(offer_id).policy.price_adjustment_days  # type: ignore[attr-defined]
    except ServiceError:
        return None
    placed = order.placed_at or order.ships_at - HANDLING_TIME
    return placed + timedelta(days=days) if days is not None else None


def _dollars(cents: int) -> str:
    return f"${cents / 100:,.2f}"
