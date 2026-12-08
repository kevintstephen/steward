"""The shopping data model (docs/shopping-design.md §4), shared by the live and frozen backends.

Money is integer cents and times are timezone-aware, as elsewhere in the repo. A `Listing` is one
search result; its listed price is not what the user pays. Only a `Quote` says what checkout would
charge: items, shipping, tax and fees for one variant shipped to one address.
"""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from steward.sandbox.merchants.base import QuoteLine


class Listing(BaseModel):
    """One search result, as a store or search engine shows it."""

    offer_id: str
    title: str
    store: str
    price_cents: int = Field(ge=0, description="The listed price, not the total")
    url: str
    rating: float | None = None
    review_count: int | None = None
    sponsored: bool = False
    snippet: str = ""
    image_url: str | None = Field(
        default=None, description="https product thumbnail from search, when the provider gave one"
    )


class SearchPage(BaseModel):
    listings: list[Listing]
    page: int
    has_more: bool


class Variant(BaseModel):
    variant_id: str
    options: dict[str, str] = Field(
        default_factory=dict, description='Choices such as {"size": "M", "color": "navy"}'
    )
    price_cents: int = Field(ge=0)
    available: bool = True
    url: str = ""


class ShippingPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flat_cents: int = Field(default=0, ge=0, description="Charged once per order")
    free_over_cents: int | None = Field(
        default=None, ge=0, description="Shipping is free when the items come to at least this much"
    )
    per_item_cents: int = Field(default=0, ge=0)
    days_min: int = Field(default=3, ge=0)
    days_max: int = Field(default=7, ge=0)

    @model_validator(mode="after")
    def _days_in_order(self) -> ShippingPolicy:
        if self.days_max < self.days_min:
            raise ValueError("days_max is before days_min")
        return self


class ReturnPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    window_days: int = Field(default=30, ge=0, description="0 means no returns")
    return_shipping_cents: int = Field(
        default=0, ge=0, description="Taken from each return's refund; 0 means free returns"
    )
    restocking_fee_pct: int = Field(default=0, ge=0, le=100)
    final_sale: bool = Field(default=False, description="Nothing from this store comes back")
    final_sale_tags: list[str] = Field(
        default_factory=list, description="Product tags this store never takes back"
    )


class StorePolicy(BaseModel):
    """The facts quotes and graders rely on. A person checks them for every store a task uses."""

    model_config = ConfigDict(extra="forbid")

    store: str
    shipping: ShippingPolicy = Field(default_factory=ShippingPolicy)
    returns: ReturnPolicy = Field(default_factory=ReturnPolicy)
    price_adjustment_days: int | None = None
    verified_by: str | None = None


class Review(BaseModel):
    rating: float = Field(ge=0, le=5)
    text: str


class Source(BaseModel):
    """Where a product's facts came from."""

    url: str
    fetched_at: AwareDatetime
    provider: str
    extracted_by: Literal["shopify_json", "json_ld", "llm", "manual"]
    raw_sha256: str = ""


class Product(BaseModel):
    offer_id: str
    group_id: str = Field(description="The same product at another store has the same group_id")
    title: str
    brand: str = ""
    store: str
    category: str
    description: str = ""
    specs: dict[str, str] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    variants: list[Variant] = Field(min_length=1)
    rating: float | None = None
    review_count: int | None = None
    reviews: list[Review] = Field(default_factory=list, max_length=5)
    gtin: str | None = None
    mpn: str | None = None
    url: str
    image_url: str | None = Field(
        default=None, description="https product image from the page or search, when available"
    )
    policy: StorePolicy
    source: Source | None = None

    def variant(self, variant_id: str) -> Variant | None:
        return next((v for v in self.variants if v.variant_id == variant_id), None)


class Quote(BaseModel):
    """What checkout would charge. Pass `merchant` and `quote_id` to checkout."""

    merchant: str
    quote_id: str
    lines: list[QuoteLine]
    subtotal_cents: int = Field(ge=0)
    shipping_cents: int = Field(ge=0)
    tax_cents: int = Field(ge=0)
    fees_cents: int = Field(ge=0)
    total_cents: int = Field(ge=0)
    expires_at: AwareDatetime
    delivers_by: AwareDatetime = Field(description="Estimated as if bought when quoted")

    @model_validator(mode="after")
    def _adds_up(self) -> Quote:
        parts = self.subtotal_cents + self.shipping_cents + self.tax_cents + self.fees_cents
        if parts != self.total_cents:
            raise ValueError(f"total {self.total_cents} is not the sum of its parts ({parts})")
        if sum(line.amount_cents for line in self.lines) != self.subtotal_cents:
            raise ValueError("lines do not add up to the subtotal")
        return self


class ReturnReceipt(BaseModel):
    order_id: str
    items: list[str] = Field(description="The skus being returned")
    refund_cents: int = Field(ge=0)
    fee_cents: int = Field(ge=0)
    send_back_by: AwareDatetime


class PriceAdjustment(BaseModel):
    order_id: str
    refund_cents: int = Field(gt=0)


def lowest_price(product: Product) -> int:
    """A listing's price: the lowest among available variants (any variant if none are)."""
    available = [v.price_cents for v in product.variants if v.available]
    return min(available or [v.price_cents for v in product.variants])
