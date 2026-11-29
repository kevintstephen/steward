"""Simulated merchants. Each serves one backend; MCP API and HTML storefront wrap it."""

from steward.sandbox.merchants.apparel import ApparelStore
from steward.sandbox.merchants.base import Merchant, MerchantState
from steward.sandbox.merchants.flight import FlightMerchant
from steward.sandbox.merchants.food import FoodDelivery
from steward.sandbox.merchants.homegoods import HomeGoods
from steward.sandbox.merchants.hotel import HotelMerchant

__all__ = [
    "ApparelStore",
    "FlightMerchant",
    "FoodDelivery",
    "HomeGoods",
    "HotelMerchant",
    "Merchant",
    "MerchantState",
]
