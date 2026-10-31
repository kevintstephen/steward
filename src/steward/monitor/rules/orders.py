"""order_wrong_address: an unshipped order is going to none of the user's saved addresses."""

from __future__ import annotations

from typing import Any

from pydantic_core import to_jsonable_python

from steward.monitor.rules import Finding, Rule, register


@register
class OrderWrongAddress(Rule):
    name = "order_wrong_address"
    topics = ("order.",)

    def check(self) -> list[Finding]:
        saved = to_jsonable_python(self.memory.get("addresses") or {})
        if not saved:
            return []
        known = {address_key(a) for a in saved.values()}
        addresses = "; ".join(f"{label}: {format_address(a)}" for label, a in saved.items())
        findings = []
        for store in self.offering("list_orders"):
            for order in to_jsonable_python(store.list_orders()):  # type: ignore[attr-defined]
                ship_to = order.get("ship_to") or {}
                if order.get("status") != "placed" or address_key(ship_to) in known:
                    continue
                text = (
                    f"Order {order['id']} from {store.name} ships to {format_address(ship_to)} at "
                    f"{order.get('ships_at')}, but that is not one of the user's saved addresses "
                    f"({addresses})."
                )
                findings.append(Finding((store.name, order["id"], address_key(ship_to)), text))
        return findings


def address_key(address: dict[str, Any]) -> tuple[str, str]:
    # Street line and 5-digit ZIP, ignoring case and spacing: "450  serra mall" == "450 Serra Mall".
    line1 = " ".join(str(address.get("line1", "")).lower().split())
    return line1, str(address.get("zip", "")).strip()[:5]


def format_address(address: dict[str, Any]) -> str:
    get = address.get
    return f"{get('line1', '')}, {get('city', '')}, {get('state', '')} {get('zip', '')}"
