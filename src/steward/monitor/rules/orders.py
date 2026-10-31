"""order_wrong_address: an unshipped order is going to none of the user's saved addresses.

Saved addresses and orders are read through the shared `Address` and `Order` models; entries
that don't fit them (a free-text address, a store's malformed order) are skipped, and with no
usable saved address the rule stays silent rather than flagging every order.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from pydantic_core import to_jsonable_python

from steward.monitor.rules import Finding, Rule, register
from steward.sandbox.orders import Address, Order


@register
class OrderWrongAddress(Rule):
    name = "order_wrong_address"
    topics = ("order.",)

    def check(self) -> list[Finding]:
        saved = _parse(Address, (self.memory.get("addresses") or {}).items())
        if not saved:
            return []
        known = {address_key(a) for a in saved.values()}
        listed = "; ".join(f"{label}: {format_address(a)}" for label, a in saved.items())
        findings = []
        for store in self.offering("list_orders"):
            orders = _parse(Order, enumerate(store.list_orders()))  # type: ignore[attr-defined]
            for order in orders.values():
                if order.status != "placed" or address_key(order.ship_to) in known:
                    continue
                text = (
                    f"Order {order.id} from {store.name} ships to {format_address(order.ship_to)} "
                    f"at {order.ships_at.isoformat()}, but that is not one of the user's saved "
                    f"addresses ({listed})."
                )
                findings.append(Finding((store.name, order.id, address_key(order.ship_to)), text))
        return findings


def _parse(model: Any, items: Any) -> dict[Any, Any]:
    parsed = {}
    for key, value in items:
        try:
            parsed[key] = model.model_validate(to_jsonable_python(value))
        except ValidationError:
            continue
    return parsed


def address_key(address: Address) -> tuple[str, str]:
    # Street line and 5-digit ZIP, ignoring case and spacing: "450  serra mall" == "450 Serra Mall".
    return " ".join(address.line1.lower().split()), address.zip.strip()[:5]


def format_address(address: Address) -> str:
    return f"{address.line1}, {address.city}, {address.state} {address.zip}"
