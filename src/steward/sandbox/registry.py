"""Service classes by kind, as named in a task's `environment.services` (`kind:` key)."""

from __future__ import annotations

from steward.sandbox.merchants import (
    ApparelStore,
    FlightMerchant,
    FoodDelivery,
    HomeGoods,
    HotelMerchant,
)
from steward.sandbox.merchants.catalog import CatalogStore
from steward.sandbox.services import Calendar, Mailbox, Memory
from steward.sandbox.world import Service
from steward.shopping.live_store import LiveStore

SERVICES: dict[str, type[Service]] = {
    cls.kind: cls
    for cls in [
        Calendar,
        Memory,
        HotelMerchant,
        HomeGoods,
        Mailbox,
        FlightMerchant,
        FoodDelivery,
        ApparelStore,
        CatalogStore,
        LiveStore,
    ]
}
