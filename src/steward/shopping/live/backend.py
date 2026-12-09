"""The live backend: Google Shopping for search, the store's own page for details, Crossmint for
the total. It implements `ShoppingBackend` with `post_purchase = False`.

- `search`: one provider search per query per day (SerpApi, Serper or SearchAPI.io; cached on
  disk, and remembered for the session); filters, sorting and pages of `PAGE_SIZE` are applied here.
- `product`: the listing's store link, or the same store's link from the provider's `offers` (one
  more billed call: Google's offers on SerpApi, a web search on the others), read by `PageReader`. If the store's page can't be read, the
  listing itself becomes the product, marked as such, so a checkout can still start from the link.
- `quote`: `UniversalCheckout.start` on the variant's own link with plain instructions. It returns
  the store's exact total once Crossmint reaches the payment step. Nothing is charged here: paying
  happens only at the chat's Buy click, through the gateway, as for any real-store checkout.

Live differs from the shared interface in three ways, all kept here rather than in the shared
model: `product_from_url` reads a pasted link; `quote` also takes the most to spend and the budget
category, and returns a `CheckoutTotal` or `StoreQuestion` (Crossmint gives a total, not a
breakdown); and the after-purchase calls refuse, since live orders are with the store.
`live_tools` gives the chat its tools.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, NoReturn

from pydantic import BaseModel, Field

from steward.commerce.crossmint import UniversalCheckout
from steward.commerce.policy import KNOWN_CATEGORIES
from steward.sandbox.orders import Address, Order
from steward.sandbox.world import ServiceError
from steward.shopping.backend import PAGE_SIZE
from steward.shopping.live.models import (
    CheckoutTotal,
    LiveProduct,
    LiveVariant,
    StoreQuestion,
    describe,
    pick_variant,
)
from steward.shopping.live.pages import PageReader
from steward.shopping.live.search import SearchHit, SearchProvider
from steward.shopping.models import Listing, PriceAdjustment, ReturnReceipt, SearchPage, Variant
from steward.shopping.tools import shopping_tools
from steward.tools.base import Tool

# The page couldn't be read, but the listing's link still works for a checkout.
_UNREADABLE = {"page_blocked", "unreadable_page", "page_failed", "blocked_by_robots", "unreachable"}


class LiveBackend:
    post_purchase = False

    def __init__(
        self,
        search: SearchProvider,
        pages: PageReader,
        checkout: UniversalCheckout,
        before_quote: Callable[[], None] | None = None,
    ) -> None:
        self.search_client = search
        self.pages = pages
        self.checkout = checkout
        self.name = checkout.name
        self.before_quote = before_quote
        self._queries: dict[str, list[SearchHit]] = {}
        self._hits: dict[str, SearchHit] = {}
        self._products: dict[str, LiveProduct] = {}

    # --- ShoppingBackend ---------------------------------------------------------------------

    def search(
        self,
        query: str,
        max_price_cents: int | None = None,
        store: str | None = None,
        sort: Literal["relevance", "price"] = "relevance",
        page: int = 1,
    ) -> SearchPage:
        key = " ".join(query.casefold().split())
        if not key:
            raise ServiceError(
                "no_results", "Search for something: a few words a shopper would type."
            )
        if key not in self._queries:
            self._queries[key] = self.search_client.search(query)
        hits = self._queries[key]
        for h in hits:
            self._hits.setdefault(h.listing.offer_id, h)
        listings: list[Listing] = [
            h.listing
            for h in hits
            if (max_price_cents is None or h.listing.price_cents <= max_price_cents)
            and (store is None or store.casefold() in h.listing.store.casefold())
        ]
        if sort == "price":
            listings.sort(key=lambda x: x.price_cents)
        start = (page - 1) * PAGE_SIZE
        shown = listings[start : start + PAGE_SIZE]
        if not shown:
            raise ServiceError("no_results", f"No listings for {query!r} on page {page}.")
        return SearchPage(listings=shown, page=page, has_more=len(listings) > start + PAGE_SIZE)

    def product(self, offer_id: str) -> LiveProduct:
        if offer_id in self._products:
            return self._products[offer_id]
        hit = self._hits.get(offer_id)
        if hit is None:
            raise ServiceError(
                "unknown_offer",
                f"{offer_id!r} isn't from a search in this conversation. Search first, or read a "
                "link with shopping_page.",
            )
        target = hit.listing.url or self._store_link(hit)
        if not target:
            raise ServiceError(
                "no_store_link",
                f"Google doesn't give a link to {hit.listing.store}'s own page for this listing, "
                "so it can't be checked out. Pick another listing.",
            )
        try:
            product = self.pages.read(target, offer_id, hit.listing.store)
        except ServiceError as e:
            if e.code not in _UNREADABLE:
                raise
            product = _from_listing(hit, target, e.code)
        product = product.model_copy(
            update={
                "rating": product.rating if product.rating is not None else hit.listing.rating,
                "review_count": product.review_count
                if product.review_count is not None
                else hit.listing.review_count,
                "image_url": product.image_url or hit.listing.image_url,
            }
        )
        self._products[product.offer_id] = product
        return product

    def quote(
        self,
        offer_id: str,
        variant_id: str | None = None,
        qty: int = 1,
        ship_to: Address | None = None,
        max_total_cents: int | None = None,
        category: str = "",
    ) -> CheckoutTotal | StoreQuestion:
        """`ship_to` is ignored: real orders ship to the Wallet's address."""
        product = self._products.get(offer_id) or self.product(offer_id)
        variant = pick_variant(product, variant_id)
        if getattr(variant, "available", None) is False:
            raise ServiceError(
                "unavailable", f"{product.title} ({describe(variant)}) is out of stock."
            )
        if max_total_cents is None:
            raise ServiceError(
                "needs_max_total",
                "Give max_total_cents: the most to spend with shipping and tax, within the user's "
                "real-purchase limit and budget.",
            )
        category = category.strip().casefold()
        if category not in KNOWN_CATEGORIES:
            # Checked now, not at the Buy click a minute later: a real purchase needs one.
            raise ServiceError(
                "needs_category",
                f"Give category, the budget it counts against: one of {', '.join(KNOWN_CATEGORIES)}.",
            )
        link = variant.url or product.url
        if not link.startswith("https://"):
            raise ServiceError(
                "bad_url", f"The store's link isn't https, so it can't check out: {link}"
            )
        if self.before_quote is not None:
            self.before_quote()
        result = self.checkout.start(
            link, instructions(product, variant, qty), max_total_cents, category
        )
        status = result.get("status")
        detail = describe(variant)
        if status == "ready_to_pay":
            return CheckoutTotal(
                merchant=self.name,
                quote_id=str(result["id"]),
                store=str(result.get("store") or product.store),
                title=f"{product.title} ({detail})" if detail else product.title,
                total_cents=int(result["total_cents"]),
            )
        if status == "needs_answer":
            return StoreQuestion(
                merchant=self.name,
                quote_id=str(result["id"]),
                question=str(result.get("question") or ""),
                fields=list(result.get("fields") or []),
            )
        reason = str(result.get("detail") or status or "no reason given")
        raise ServiceError("checkout_failed", f"The store's checkout stopped: {reason}")

    def list_orders(self) -> list[Order]:
        return []  # real orders are with the store

    def cancel(self, order_id: str) -> Order:
        _not_live()

    def start_return(self, order_id: str, items: list[str], reason: str) -> ReturnReceipt:
        _not_live()

    def price_adjustment(self, order_id: str) -> PriceAdjustment:
        _not_live()

    def update_shipping_address(self, order_id: str, ship_to: Address) -> Order:
        _not_live()

    # --- Live only -------------------------------------------------------------------------------

    def product_from_url(self, url: str) -> LiveProduct:
        """A product page the user linked, read the same way. Quote it by its `offer_id`."""
        product = self.pages.read(url)
        self._products[product.offer_id] = product
        return product

    def listed(self, offer_id: str, variant_id: str | None = None) -> dict[str, Any] | None:
        """What this conversation's search or page reads say about an offer, without fetching:
        {"price_cents", "price_from": "page" | "search", "sponsored": bool | None, "store"},
        or None for an offer it hasn't seen. A read store page beats the search listing."""
        hit, product = self._hits.get(offer_id), self._products.get(offer_id)
        if hit is None and product is None:
            return None
        price, price_from = None, None
        if product is not None:
            variants = product.variants
            if variant_id is not None:
                variants = [v for v in variants if v.variant_id == variant_id]
            prices = {v.price_cents for v in variants}
            if len(prices) == 1:
                price, price_from = prices.pop(), "page"
        if price is None and hit is not None:
            price, price_from = hit.listing.price_cents, "search"
        return {
            "price_cents": price,
            "price_from": price_from,
            "sponsored": hit.listing.sponsored if hit is not None else None,
            "store": hit.listing.store if hit is not None else product.store if product else "",
        }

    def _store_link(self, hit: SearchHit) -> str:
        """The same store's link from Google's offers for the product, if Google has one: an
        exact name match first, then a looser one ("Walmart" for "Walmart - Aojiolo")."""
        if not hit.offers_token:
            return ""
        offers = self.search_client.offers(hit.offers_token)
        want = _store_key(hit.listing.store)
        for loose in (False, True):
            for offer in offers:
                have = _store_key(offer.store)
                if have and want and (have == want or (loose and (have in want or want in have))):
                    return offer.url
        return ""


# --- The chat's tools ------------------------------------------------------------------------------


class LiveQuoteArgs(BaseModel):
    offer_id: str = Field(description="From shopping_search or shopping_page")
    variant_id: str | None = Field(
        default=None, description="From the product's variants; needed when it has several"
    )
    qty: int = Field(default=1, ge=1)
    max_total_cents: int = Field(
        gt=0,
        description="The most to spend, shipping and tax included, within the user's "
        "real-purchase limit and budget",
    )
    category: str = Field(
        description="The budget it counts against: one of " + ", ".join(KNOWN_CATEGORIES)
    )


class PageArgs(BaseModel):
    url: str = Field(description="A product page link (https), such as one the user pasted")


def live_tools(backend: LiveBackend) -> list[Tool]:
    """The shared search and product tools (described for live), `shopping_page` for links, and a
    live `shopping_quote`. No order tools: real orders are with the store."""
    shared = {t.name: t for t in shopping_tools(backend, post_purchase=False)}  # type: ignore[arg-type]
    search, product = shared["shopping_search"], shared["shopping_product"]
    return [
        Tool(
            search.name,
            search.description + " Searches Google Shopping, so results change over time.",
            search.params,
            search.handler,
        ),
        Tool(
            product.name,
            product.description + " Reads the store's own page, which takes a few seconds; its "
            "notes say what the page didn't (the store's policy isn't read yet).",
            product.params,
            product.handler,
        ),
        Tool(
            "shopping_page",
            "Read a product page from a link, the same way as shopping_product. Quote it with "
            "shopping_quote and its offer_id.",
            PageArgs,
            lambda a: backend.product_from_url(a.url),
        ),
        Tool(
            "shopping_quote",
            "Start the store's real checkout for one variant through Crossmint, which takes about "
            "a minute, and get the exact total with shipping and tax once it reaches the payment "
            "step. Nothing is charged. It ships to the address on the Wallet page. If the store "
            "asks something first, the result says so: answer with real_store_answer. Then show "
            "the total to the user with offer_purchase, using this result's merchant and quote_id.",
            LiveQuoteArgs,
            lambda a: backend.quote(
                a.offer_id, a.variant_id, a.qty, None, a.max_total_cents, a.category
            ),
        ),
    ]


# --- Helpers ---------------------------------------------------------------------------------------


def instructions(product: LiveProduct, variant: Variant, qty: int) -> str:
    """What Crossmint's agent should buy, in plain words, with the store's own text cut short and
    on one line (it's the store's text, not ours). No address: it ships to the Wallet's."""
    what = f"{qty} of the product on this page, {_clean(product.title, 80)}"
    options = ", ".join(f"{_clean(k, 20)} {_clean(v, 40)}" for k, v in variant.options.items())
    if options:
        what += f" ({options})"
    return f"Buy {what}. Standard shipping. Nothing else."


def _clean(text: str, limit: int) -> str:
    text = "".join(ch for ch in " ".join(str(text).split()) if ch.isprintable())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _store_key(name: str) -> str:
    return " ".join(name.casefold().split())


def _not_live() -> NoReturn:
    raise ServiceError(
        "not_available_live",
        "Real orders are managed at the store: tell the user how to do it there.",
    )


def _from_listing(hit: SearchHit, url: str, reason: str) -> LiveProduct:
    """The listing as a product, when the store's page couldn't be read."""
    listing = hit.listing
    return LiveProduct(
        offer_id=listing.offer_id,
        group_id=listing.offer_id,
        title=listing.title,
        store=listing.store,
        category="",
        variants=[LiveVariant(variant_id="default", price_cents=listing.price_cents)],
        rating=listing.rating,
        review_count=listing.review_count,
        url=url,
        image_url=listing.image_url,
        notes=[
            (
                f"The store's page couldn't be read ({reason}), so these details are from the "
                "search listing. The checkout will show the real options and total."
            ),
            "The store's return and shipping policy hasn't been read: assume none.",
        ],
    )
