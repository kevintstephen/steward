"""What the live backend adds to the shared shopping model (`steward.shopping.models`).

The shared model is built for the catalog store, where every fact is known: a price for every
variant, its stock, the store's policy, and a quote broken down into items, shipping, tax and
fees. Live, some of that isn't known, and saying so matters more than filling it in:

- `LiveVariant.available` is None when the page didn't show stock.
- `LiveProduct.policy` is None until the store's policy has been read (S4), and `notes` says what
  the page didn't state. A default policy would tell the agent "30-day free returns" for a store
  nobody checked.
- A live quote is a Crossmint checkout: `CheckoutTotal` has the store's exact total and nothing
  else, or `StoreQuestion` when the store asks something first.

Helpers for reading prices and making stable offer ids live here too.
"""

from __future__ import annotations

import hashlib
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field

from steward.sandbox.world import ServiceError
from steward.shopping.models import Product, StorePolicy, Variant


class LiveVariant(Variant):
    available: bool | None = Field(  # type: ignore[assignment]
        default=None, description="None: the page didn't show stock"
    )


class LiveProduct(Product):
    """A product read from a store's own page. Still a `Product`, with unknowns left unknown."""

    variants: list[LiveVariant] = Field(min_length=1)  # type: ignore[assignment]
    policy: StorePolicy | None = Field(  # type: ignore[assignment]
        default=None,
        description="None: the store's policy hasn't been read, so assume nothing about returns "
        "or shipping terms",
    )
    notes: list[str] = Field(default_factory=list, description="What the page didn't say")


class CheckoutTotal(BaseModel):
    """A live quote: the store's own checkout (through Crossmint) reached its payment step with
    this exact total, shipping and tax included. Show it with offer_purchase."""

    merchant: str
    quote_id: str
    status: Literal["ready"] = "ready"
    store: str
    title: str
    total_cents: int = Field(ge=0)
    next: str = "Show it to the user with offer_purchase, using this merchant and quote_id."


class StoreQuestion(BaseModel):
    """A live checkout that stopped to ask something before it reached a total."""

    merchant: str
    quote_id: str
    status: Literal["needs_answer"] = "needs_answer"
    question: str = ""
    fields: list[dict[str, Any]] = Field(default_factory=list)
    next: str = (
        "Answer with real_store_answer (id = this quote_id). When it returns ready_to_pay, show "
        "it with offer_purchase."
    )


def pick_variant(product: Product, variant_id: str | None) -> Variant:
    """The variant asked for; the only one if there's one; an error naming the choices otherwise."""
    if variant_id is None:
        if len(product.variants) == 1:
            return product.variants[0]
        choices = ", ".join(
            f"{v.variant_id} ({describe(v) or 'no options'})" for v in product.variants[:20]
        )
        raise ServiceError("needs_variant", f"{product.title} has several variants: {choices}")
    found = product.variant(variant_id)
    if found is None:
        raise ServiceError("unknown_variant", f"{product.title} has no variant {variant_id!r}")
    return found


def describe(variant: Variant) -> str:
    return ", ".join(f"{k} {v}" for k, v in variant.options.items())


def make_offer_id(*parts: str) -> str:
    """A short id that stays the same for the same store and product across captures."""
    key = "\x1f".join(p.strip().casefold() for p in parts)
    return "of-" + hashlib.sha256(key.encode()).hexdigest()[:10]


def https_image_url(value: Any) -> str | None:
    """A usable product image URL: https only, no tracking-heavy schemes. None if missing/bad."""
    if isinstance(value, dict):
        value = value.get("url") or value.get("src") or value.get("contentUrl") or ""
    elif isinstance(value, list) and value:
        return https_image_url(value[0])
    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url.startswith("https://") or len(url) > 2000:
        return None
    return url


_AMOUNT = r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
_DOLLARS = re.compile(rf"\$\s*({_AMOUNT})")
_ANY_AMOUNT = re.compile(_AMOUNT)
# Other currencies, including other dollars (C$, A$, ...); "US$" is fine.
_OTHER_CURRENCY = re.compile(
    r"€|£|¥|₹|\b(?:EUR|GBP|JPY|CAD|AUD|NZD|INR|MXN)\b|(?<![A-Za-z])(?:C|CA|A|AU|NZ|HK|MX|R|S)\$"
)


def price_cents(value: Any) -> int | None:
    """Dollars as cents: 29.99, "29.99", "$1,299.99", "From $12", "Pack of 3 - $12.99" (the first
    amount after a $, else the first amount). None if there's no amount, or if the text names a
    currency other than US dollars."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        text = str(value)
    elif isinstance(value, str):
        if _OTHER_CURRENCY.search(value):
            return None
        m = _DOLLARS.search(value)
        amount = m.group(1) if m else None
        if amount is None:
            m2 = _ANY_AMOUNT.search(value)
            if m2 is None:
                return None
            amount = m2.group(0)
        text = amount.replace(",", "")
    else:
        return None
    try:
        cents = (Decimal(text) * 100).quantize(Decimal(1))
    except InvalidOperation:
        return None
    return int(cents) if cents >= 0 else None
