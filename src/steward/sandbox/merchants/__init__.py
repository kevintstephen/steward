"""Simulated merchants. Each serves one backend; MCP API and HTML storefront wrap it."""

from steward.sandbox.merchants.base import Merchant, MerchantState
from steward.sandbox.merchants.food import FoodDelivery
from steward.sandbox.merchants.homegoods import HomeGoods
from steward.sandbox.merchants.hotel import HotelMerchant

__all__ = ["FoodDelivery", "HomeGoods", "HotelMerchant", "Merchant", "MerchantState"]
