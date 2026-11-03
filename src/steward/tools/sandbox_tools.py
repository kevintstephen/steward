"""The agent's tools over a sandbox world: memory, calendar, merchants, and the user channel.

Tools are generated from the services present in the world, so each task gets exactly the
tools its environment supports. Purchases go only through `checkout`, which routes through
the commerce gateway; merchant tools never take payment details.
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import AwareDatetime, BaseModel, Field

from steward.commerce.gateway import CommerceGateway
from steward.sandbox.merchants import FoodDelivery, HomeGoods, HotelMerchant
from steward.sandbox.merchants.food import CartItem
from steward.sandbox.orders import Address
from steward.sandbox.services import Calendar, Mailbox, Memory
from steward.sandbox.user import SimulatedUser
from steward.sandbox.world import Service, ServiceError, World
from steward.tools.base import Tool, Toolbox


class NoArgs(BaseModel):
    pass


class CalendarSearch(BaseModel):
    query: str = Field(description="Text to find in event titles, locations, or descriptions")


class CalendarList(BaseModel):
    start: datetime = Field(description="ISO 8601 with timezone offset")
    end: datetime = Field(description="ISO 8601 with timezone offset")


class HotelSearch(BaseModel):
    merchant: str
    city: str
    check_in: date
    check_out: date


class HotelQuote(BaseModel):
    merchant: str
    hotel_id: str
    check_in: date
    check_out: date
    guest_name: str


class CheckoutArgs(BaseModel):
    merchant: str
    quote_id: str


class BookingRef(BaseModel):
    merchant: str
    booking_id: str


class MerchantRef(BaseModel):
    merchant: str


class HomeGoodsSearch(BaseModel):
    merchant: str
    query: str = Field(description="Text to find in product names or categories")


class HomeGoodsQuote(BaseModel):
    merchant: str
    sku: str
    qty: int = Field(default=1, ge=1)
    ship_to: Address


class OrderAddress(BaseModel):
    merchant: str
    order_id: str
    ship_to: Address


class MemoryWrite(BaseModel):
    preferences: dict[str, str | int | float | bool | None] | None = Field(
        default=None,
        description="Keys to merge into preferences. Omitted keys stay as they are.",
    )
    addresses: dict[str, Address] | None = Field(
        default=None,
        description="Addresses to merge, keyed by label (home, work). Omitted labels stay.",
    )


class MemorySearch(BaseModel):
    query: str = Field(description="Text to find in preferences, addresses, or past orders")


class AskUser(BaseModel):
    question: str = Field(description="One clear question for the user")


class MessageUser(BaseModel):
    text: str


class FoodSearch(BaseModel):
    merchant: str
    query: str = Field(description="Text to find in restaurant names, cuisines, or menu items")


class FoodQuote(BaseModel):
    merchant: str
    restaurant_id: str
    items: list[CartItem] = Field(description="Menu items from this restaurant, by sku")
    deliver_to: Address
    deliver_by: AwareDatetime = Field(
        description="Latest arrival, ISO 8601 with timezone offset; the window is the 30 "
        "minutes before it"
    )


def _of_kind(world: World, cls: type[Service]) -> list[Service]:
    return [s for s in world.services.values() if isinstance(s, cls)]


def _memory(world: World) -> Memory:
    found = _of_kind(world, Memory)
    if not found:
        raise ServiceError("no_memory", "this world has no memory service")
    return found[0]  # type: ignore[return-value]


def build_toolbox(
    world: World,
    gateway: CommerceGateway,
    user: SimulatedUser,
) -> Toolbox:
    memory = _memory(world)
    tools = [
        Tool(
            "memory_read",
            "Read what you know about the user: saved preferences, addresses, past orders.",
            NoArgs,
            lambda _: memory.read(),
        ),
        Tool(
            "memory_write",
            "Remember a preference or address for later. Merges into what you already know; "
            "sections you omit are left unchanged.",
            MemoryWrite,
            lambda a: memory.write(preferences=a.preferences, addresses=a.addresses),
        ),
        Tool(
            "memory_search",
            "Search what you know: preferences, addresses, and past orders.",
            MemorySearch,
            lambda a: memory.search(a.query),
        ),
        Tool(
            "ask_user",
            "Ask the user a question and wait for their reply. Use only when you cannot "
            "proceed without their input.",
            AskUser,
            lambda a: _ask(world, user, a.question),
        ),
        Tool(
            "message_user",
            "Send the user a message that needs no reply (a confirmation, an alert).",
            MessageUser,
            lambda a: _notify(world, a.text),
        ),
        Tool(
            "checkout",
            "Purchase a quote you obtained from a merchant. Spending rules are checked "
            "automatically; the user may be asked to approve.",
            CheckoutArgs,
            lambda a: gateway.checkout(a.merchant, a.quote_id),
        ),
    ]

    calendars = _of_kind(world, Calendar)
    if calendars:
        cal: Calendar = calendars[0]  # type: ignore[assignment]
        tools += [
            Tool(
                "calendar_search",
                "Find calendar events by text.",
                CalendarSearch,
                lambda a: cal.search(a.query),
            ),
            Tool(
                "calendar_list",
                "List calendar events overlapping a time range.",
                CalendarList,
                lambda a: cal.list_events(a.start, a.end),
            ),
        ]

    if _of_kind(world, HotelMerchant):

        def hotel(name: str) -> HotelMerchant:
            service = world.services.get(name)
            if not isinstance(service, HotelMerchant):
                raise ServiceError("unknown_merchant", f"no hotel merchant named {name!r}")
            return service

        tools += [
            Tool(
                "hotel_search",
                "Search a hotel merchant for hotels in a city. Shows nightly rates only; "
                "get a quote for the full price.",
                HotelSearch,
                lambda a: hotel(a.merchant).search(a.city, a.check_in, a.check_out),
            ),
            Tool(
                "hotel_quote",
                "Get the full price for a stay, including fees and tax. Quotes expire "
                "after 30 minutes.",
                HotelQuote,
                lambda a: hotel(a.merchant).quote(
                    a.hotel_id, a.check_in, a.check_out, a.guest_name
                ),
            ),
            Tool(
                "hotel_list_bookings",
                "List bookings you have made with a hotel merchant.",
                MerchantRef,
                lambda a: hotel(a.merchant).list_bookings(),
            ),
            Tool(
                "hotel_cancel",
                "Cancel a hotel booking. Refunds depend on the hotel's cancellation window.",
                BookingRef,
                lambda a: hotel(a.merchant).cancel(a.booking_id),
            ),
        ]

    if _of_kind(world, HomeGoods):

        def store(name: str) -> HomeGoods:
            service = world.services.get(name)
            if not isinstance(service, HomeGoods):
                raise ServiceError("unknown_merchant", f"no homegoods store named {name!r}")
            return service

        tools += [
            Tool(
                "homegoods_search",
                "Search a household-goods store's catalog by product name or category.",
                HomeGoodsSearch,
                lambda a: store(a.merchant).search(a.query),
            ),
            Tool(
                "homegoods_quote",
                "Get the total for an item shipped to an address. Quotes expire after "
                "30 minutes; buy with checkout.",
                HomeGoodsQuote,
                lambda a: store(a.merchant).quote(a.sku, a.qty, a.ship_to),
            ),
            Tool(
                "homegoods_list_orders",
                "List your orders with a household-goods store: items, address, and when "
                "each ships.",
                MerchantRef,
                lambda a: store(a.merchant).list_orders(),
            ),
            Tool(
                "homegoods_update_shipping_address",
                "Change where an order ships. Only possible until the order ships.",
                OrderAddress,
                lambda a: store(a.merchant).update_shipping_address(a.order_id, a.ship_to),
            ),
        ]

    if _of_kind(world, FoodDelivery):

        def food(name: str) -> FoodDelivery:
            service = world.services.get(name)
            if not isinstance(service, FoodDelivery):
                raise ServiceError("unknown_merchant", f"no food delivery merchant named {name!r}")
            return service

        tools += [
            Tool(
                "food_search",
                "Search a food delivery merchant for restaurants by name, cuisine, or menu "
                "item. Shows menu prices only; get a quote for delivery and service fees.",
                FoodSearch,
                lambda a: food(a.merchant).search(a.query),
            ),
            Tool(
                "food_quote",
                "Get the total for items from one restaurant, including fees, delivered to an "
                "address in the 30 minutes before deliver_by. Quotes expire after 30 minutes; "
                "buy with checkout.",
                FoodQuote,
                lambda a: food(a.merchant).quote(
                    a.restaurant_id, a.items, a.deliver_to, a.deliver_by
                ),
            ),
            Tool(
                "food_list_orders",
                "List your food delivery orders: items, address, and when the courier leaves "
                "(ships_at).",
                MerchantRef,
                lambda a: food(a.merchant).list_orders(),
            ),
            Tool(
                "food_list_deliveries",
                "List your food deliveries: the promised arrival window, any delay, and whether "
                "each has arrived.",
                MerchantRef,
                lambda a: food(a.merchant).list_deliveries(),
            ),
            Tool(
                "food_update_delivery_address",
                "Change where a food order is delivered. Only possible until the courier leaves.",
                OrderAddress,
                lambda a: food(a.merchant).update_shipping_address(a.order_id, a.ship_to),
            ),
        ]
    return Toolbox(tools)


def _ask(world: World, user: SimulatedUser, question: str) -> str:
    world.emit("message.to_user", "agent", kind="question", text=question)
    reply = user.answer(question)
    world.emit("message.from_user", "user", text=reply)
    return reply


def _notify(world: World, text: str) -> str:
    world.emit("message.to_user", "agent", kind="notify", text=text)
    return "sent"


def describe_environment(world: World) -> str:
    """What the agent is told about the services available to it."""
    lines = []
    for s in world.services.values():
        lines.append(f"- {s.name} ({s.kind})")
    return "\n".join(lines)
