"""Shopping across real stores: one data model and one set of tools over two backends.

See docs/shopping-design.md. The frozen backend is the catalog store (a sandbox service); the live
backend searches the web and checks out through Crossmint.
"""

from steward.shopping.backend import PAGE_SIZE, ShoppingBackend
from steward.shopping.models import (
    Listing,
    PriceAdjustment,
    Product,
    Quote,
    ReturnPolicy,
    ReturnReceipt,
    Review,
    SearchPage,
    ShippingPolicy,
    Source,
    StorePolicy,
    Variant,
)
from steward.shopping.tools import shopping_tools

__all__ = [
    "PAGE_SIZE",
    "Listing",
    "PriceAdjustment",
    "Product",
    "Quote",
    "ReturnPolicy",
    "ReturnReceipt",
    "Review",
    "SearchPage",
    "ShippingPolicy",
    "ShoppingBackend",
    "Source",
    "StorePolicy",
    "Variant",
    "shopping_tools",
]
