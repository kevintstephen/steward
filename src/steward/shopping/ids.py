"""Stable ids for shopping data (docs/shopping-design.md §4).

`offer_id` names one store's product and stays the same across captures. `group_key` names the
product itself, so the same item at different stores lands in one group.
"""

from __future__ import annotations

import hashlib
import re


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def offer_id(domain: str, store_product_id: str) -> str:
    """From the store's domain and the store's own id for the product."""
    return "o-" + _short_hash(f"{domain.casefold()}|{store_product_id}")


def normalize_title(title: str) -> str:
    """Lowercase words and digits only: "Merino Crew-Neck, Navy" -> "merino crew neck navy"."""
    return " ".join(re.findall(r"[a-z0-9]+", title.casefold()))


def group_key(brand: str, title: str, gtin: str | None = None, mpn: str | None = None) -> str:
    """GTIN when the page has one, else brand plus MPN, else brand plus normalized title."""
    if gtin:
        return "gtin:" + gtin.lstrip("0")
    if mpn:
        return f"mpn:{normalize_title(brand)}:{mpn.casefold()}"
    return f"title:{normalize_title(brand)}:{normalize_title(title)}"


def group_id(brand: str, title: str, gtin: str | None = None, mpn: str | None = None) -> str:
    return "g-" + _short_hash(group_key(brand, title, gtin, mpn))
