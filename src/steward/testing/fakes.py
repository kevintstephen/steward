"""Reference fakes, one per contract, to build and test against before another lane's work lands."""

from __future__ import annotations

from pydantic import BaseModel, Field

from steward.sandbox.orders import Order, ShipsOrders
from steward.sandbox.world import Service


class FakeOrderStoreState(BaseModel):
    orders: list[Order] = Field(default_factory=list)


class FakeOrderStore(ShipsOrders, Service):
    """The order interface and nothing else: no catalog, quotes or checkout. Seed it with orders."""

    kind = "fake-store"
    State = FakeOrderStoreState
    state: FakeOrderStoreState
