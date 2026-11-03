"""Service classes by kind, as named in a task's `environment.services` (`kind:` key)."""

from __future__ import annotations

from steward.sandbox.merchants import FlightMerchant, HomeGoods, HotelMerchant
from steward.sandbox.services import Calendar, Memory
from steward.sandbox.world import Service

SERVICES: dict[str, type[Service]] = {
    cls.kind: cls
    for cls in [
        Calendar,
        Memory,
        HotelMerchant,
        HomeGoods,
        FlightMerchant,
    ]
}
