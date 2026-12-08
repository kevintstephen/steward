"""Stable ids for shopping data (docs/shopping-design.md §4).

`offer_id` names one store's product and stays the same across captures. `group_key` names the
product itself, so the same item at different stores lands in one group.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def offer_id(domain: str, store_product_id: str) -> str:
    """From the store's domain and the store's own id for the product."""
    return "o-" + _short_hash(f"{domain.casefold()}|{store_product_id}")


def normalize_title(title: str) -> str:
    """Lowercase words and digits, accents dropped: "Crème Crew-Neck, Navy" -> "creme crew neck
    navy". Letters in any script count."""
    plain = "".join(
        c for c in unicodedata.normalize("NFKD", title.casefold()) if not unicodedata.combining(c)
    )
    return " ".join(re.findall(r"[^\W_]+", plain))


def _real_gtin(gtin: str | None) -> str | None:
    """The barcode's digits without leading zeros, or None for a placeholder or a typo."""
    digits = re.sub(r"[\s-]", "", gtin or "")
    if not digits.isdigit() or not 8 <= len(digits) <= 14 or not digits.strip("0"):
        return None
    return digits.lstrip("0")


def group_key(brand: str, title: str, gtin: str | None = None, mpn: str | None = None) -> str:
    """A real GTIN when the page has one, else brand plus MPN, else brand plus normalized title."""
    real = _real_gtin(gtin)
    if real:
        return "gtin:" + real
    if mpn and normalize_title(brand):
        return f"mpn:{normalize_title(brand)}:{mpn.casefold()}"
    return f"title:{normalize_title(brand)}:{normalize_title(title)}"


def group_id(brand: str, title: str, gtin: str | None = None, mpn: str | None = None) -> str:
    return "g-" + _short_hash(group_key(brand, title, gtin, mpn))
