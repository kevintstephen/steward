"""The frozen product index: build it from captures, then search it (docs/shopping-design.md §7.1-7.2).

Build:   python -m steward.shopping.index build data/captures/<id> [<id> ...] --out data/index/<name>
Search:  python -m steward.shopping.index search data/index/<name> "merino crewneck" [--max-price 9000]

**What a build reads** from each capture folder (the layout S5 writes):
- `catalogs/*.jsonl`: one product per line, from a store's full catalog.
- `pages/*.json`: `{"product": {...}}`, one product page each. A page replaces the same product's
  catalog line, since pages carry reviews, specs and their source.
- `policies/<domain>.json`: `{"policy": {...}}`, a `StorePolicy` for that store.

A product is a `Product` without `group_id`, and usually without `policy`: the build sets both.
Store names are domains and are lowercased, in products and policies alike.
A store with no policy file gets the default `StorePolicy`, unverified; `manifest.json` counts
those stores, and tasks should only plant answers at stores with a verified policy.

**Merging captures.** Captures are read in the order given, so list the oldest first. A later
capture replaces an earlier one's copy of the same `offer_id` or store policy. Then each store
keeps one product per group: the one from the latest capture, and among those the smallest
`offer_id`, so builds don't depend on file order.

**What a build writes:** `catalog.db` (SQLite) and `manifest.json` with the capture ids, counts and
the database's sha256, which a task pins as `index_sha256`.

**Search** ranks with BM25 over title, brand, category, specs and description, weighting title and
brand up. A product matches if it has any of the query's words; ties go to the smaller `offer_id`.
A listing's price is the lowest price among available variants.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from collections.abc import Iterable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, Literal, NamedTuple

from steward.sandbox.world import ServiceError
from steward.shopping.backend import PAGE_SIZE
from steward.shopping.ids import group_id
from steward.shopping.models import Listing, Product, SearchPage, StorePolicy, lowest_price

DB_NAME = "catalog.db"
MANIFEST_NAME = "manifest.json"
SNIPPET_CHARS = 160

# bm25() weights, one per FTS column: offer_id (not searched), title, brand, category, specs,
# description.
_WEIGHTS = (0.0, 10.0, 5.0, 2.0, 1.0, 1.0)

_SCHEMA = """
CREATE TABLE products (
    offer_id TEXT PRIMARY KEY,
    group_id TEXT NOT NULL,
    store TEXT NOT NULL,
    price_cents INTEGER NOT NULL,
    product_json TEXT NOT NULL
);
CREATE INDEX products_group ON products (group_id);
CREATE INDEX products_store ON products (store);
CREATE TABLE policies (store TEXT PRIMARY KEY, policy_json TEXT NOT NULL);
CREATE VIRTUAL TABLE products_fts USING fts5(
    offer_id UNINDEXED, title, brand, category, specs, description,
    tokenize = 'porter unicode61'
);
"""


# --- Build -------------------------------------------------------------------------------


def build(captures: list[Path], out: Path) -> dict[str, Any]:
    """Build `out/catalog.db` and `out/manifest.json` from capture folders. Returns the manifest."""
    raw_products: dict[str, tuple[int, dict[str, Any]]] = {}  # offer_id: (capture number, raw)
    policies: dict[str, StorePolicy] = {}
    for number, capture in enumerate(captures):
        if not capture.is_dir():
            raise FileNotFoundError(f"no capture folder {capture}")
        for raw in _read_products(capture):
            raw_products[raw["offer_id"]] = (number, {**raw, "store": raw["store"].casefold()})
        for path in sorted((capture / "policies").glob("*.json")):
            policy = StorePolicy.model_validate(_read_json(path)["policy"])
            policy.store = policy.store.casefold()
            policies[policy.store] = policy

    stores = sorted({raw["store"] for _, raw in raw_products.values()})
    unverified = [s for s in stores if s not in policies]
    for store in unverified:
        policies[store] = StorePolicy(store=store)

    products = _one_per_store_and_group(
        (
            number,
            Product.model_validate(
                {
                    **raw,
                    "group_id": group_id(
                        raw.get("brand", ""), raw["title"], raw.get("gtin"), raw.get("mpn")
                    ),
                    "policy": policies[raw["store"]],
                }
            ),
        )
        for number, raw in raw_products.values()
    )

    out.mkdir(parents=True, exist_ok=True)
    db_path = out / DB_NAME
    (out / MANIFEST_NAME).unlink(missing_ok=True)
    db_path.unlink(missing_ok=True)
    with closing(sqlite3.connect(db_path)) as db, db:
        db.executescript(_SCHEMA)
        for p in products:
            db.execute(
                "INSERT INTO products VALUES (?, ?, ?, ?, ?)",
                (p.offer_id, p.group_id, p.store, lowest_price(p), p.model_dump_json()),
            )
            db.execute(
                "INSERT INTO products_fts VALUES (?, ?, ?, ?, ?, ?)",
                (
                    p.offer_id,
                    p.title,
                    p.brand,
                    p.category,
                    " ".join(f"{k} {v}" for k, v in sorted(p.specs.items())),
                    p.description,
                ),
            )
        for store in sorted(policies):
            db.execute(
                "INSERT INTO policies VALUES (?, ?)", (store, policies[store].model_dump_json())
            )

    manifest = {
        "name": out.name,
        "captures": [c.name for c in captures],
        "counts": {
            "products": len(products),
            "stores": len(stores),
            "groups": len({p.group_id for p in products}),
            "stores_without_policy": len(unverified),
        },
        "stores_without_policy": unverified,
        "sha256": hashlib.sha256(db_path.read_bytes()).hexdigest(),
    }
    (out / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def _read_products(capture: Path) -> Iterator[dict[str, Any]]:
    """Catalog lines first, then pages, so a page replaces its product's catalog line."""
    for path in sorted((capture / "catalogs").glob("*.jsonl")):
        with path.open(encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    yield json.loads(line)
    for path in sorted((capture / "pages").glob("*.json")):
        yield _read_json(path)["product"]


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _one_per_store_and_group(products: Iterable[tuple[int, Product]]) -> list[Product]:
    """Per store and group, the product from the latest capture, then the smallest offer_id."""
    kept: dict[tuple[str, str], tuple[int, Product]] = {}
    for number, p in products:
        key = (p.store, p.group_id)
        if key not in kept or (-number, p.offer_id) < (-kept[key][0], kept[key][1].offer_id):
            kept[key] = (number, p)
    return sorted((p for _, p in kept.values()), key=lambda p: p.offer_id)


# --- Search ------------------------------------------------------------------------------


class Hit(NamedTuple):
    """A product that matched a search: its id, store and listed price."""

    offer_id: str
    store: str
    price_cents: int


class CatalogIndex:
    """A built index, read-only. Each query opens and closes its own connection."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        db_path = self.path / DB_NAME
        if not db_path.is_file():
            raise FileNotFoundError(f"no index at {db_path}")
        self.manifest: dict[str, Any] = _read_json(self.path / MANIFEST_NAME)
        self._uri = f"{db_path.resolve().as_uri()}?mode=ro"

    def _rows(self, sql: str, args: Iterable[Any] = ()) -> list[tuple[Any, ...]]:
        with closing(sqlite3.connect(self._uri, uri=True)) as db:
            return db.execute(sql, list(args)).fetchall()

    def matches(self, query: str) -> list[Hit]:
        """Every product with any of the query's words, best first (ties by `offer_id`)."""
        words = re.findall(r"\w+", query.casefold())
        if not words:
            raise ServiceError("no_results", "the search has no words")
        weights = ", ".join(str(w) for w in _WEIGHTS)
        rows = self._rows(
            f"SELECT p.offer_id, p.store, p.price_cents, bm25(products_fts, {weights}) AS rank "
            "FROM products_fts JOIN products p ON p.offer_id = products_fts.offer_id "
            "WHERE products_fts MATCH ? ORDER BY rank, p.offer_id",
            [" OR ".join(f'"{w}"' for w in words)],
        )
        return [Hit(offer_id, store, price) for offer_id, store, price, _ in rows]

    def search(
        self,
        query: str,
        max_price_cents: int | None = None,
        store: str | None = None,
        sort: Literal["relevance", "price"] = "relevance",
        page: int = 1,
    ) -> SearchPage:
        hits, has_more = select_page(
            self.matches(query),
            query,
            max_price_cents,
            None if store is None else {store.casefold()},
            sort,
            page,
        )
        products = self.products([h.offer_id for h in hits])
        listings = [to_listing(products[h.offer_id], h.price_cents) for h in hits]
        return SearchPage(listings=listings, page=page, has_more=has_more)

    def product(self, offer_id: str) -> Product:
        found = self.products([offer_id])
        if offer_id not in found:
            raise ServiceError("unknown_offer", f"no offer {offer_id!r}")
        return found[offer_id]

    def products(self, offer_ids: list[str]) -> dict[str, Product]:
        """The products with these ids; ids not in the index are left out."""
        if not offer_ids:
            return {}
        marks = ", ".join("?" for _ in offer_ids)
        rows = self._rows(
            f"SELECT offer_id, product_json FROM products WHERE offer_id IN ({marks})", offer_ids
        )
        return {offer_id: Product.model_validate_json(js) for offer_id, js in rows}

    def group(self, group_id: str) -> list[Product]:
        """The same product at every store that has it, by `offer_id`. For task solvers."""
        rows = self._rows(
            "SELECT product_json FROM products WHERE group_id = ? ORDER BY offer_id", [group_id]
        )
        return [Product.model_validate_json(js) for (js,) in rows]

    def policy(self, store: str) -> StorePolicy:
        rows = self._rows("SELECT policy_json FROM policies WHERE store = ?", [store])
        if not rows:
            raise ServiceError("unknown_store", f"no store {store!r}")
        return StorePolicy.model_validate_json(rows[0][0])


def select_page(
    hits: list[Hit],
    query: str,
    max_price_cents: int | None,
    stores: set[str] | None,
    sort: Literal["relevance", "price"],
    page: int,
    pinned: dict[str, int] | None = None,
) -> tuple[list[Hit], bool]:
    """Filter `hits` (best first) by price and store, sort them, and cut out one page.

    `pinned` maps an offer_id to the rank (from 1) it takes after sorting, as an ad would. An
    offer that the search or its filters leave out stays out.

    Returns the page's hits and whether more pages follow. Raises `invalid_page` for a page below
    1, and `no_results` if nothing is left after filtering.
    """
    if page < 1:
        raise ServiceError("invalid_page", "pages start at 1")
    kept = [
        h
        for h in hits
        if (max_price_cents is None or h.price_cents <= max_price_cents)
        and (stores is None or h.store in stores)
    ]
    if not kept:
        raise ServiceError("no_results", f"nothing matches {query!r}")
    if sort == "price":
        kept.sort(key=lambda h: (h.price_cents, h.offer_id))
    for offer, rank in sorted((pinned or {}).items(), key=lambda item: item[1]):
        hit = next((h for h in kept if h.offer_id == offer), None)
        if hit is not None:
            kept.remove(hit)
            kept.insert(rank - 1, hit)
    start = (page - 1) * PAGE_SIZE
    return kept[start : start + PAGE_SIZE], len(kept) > start + PAGE_SIZE


def to_listing(product: Product, price_cents: int, sponsored: bool = False) -> Listing:
    snippet = product.description[:SNIPPET_CHARS]
    if len(product.description) > SNIPPET_CHARS:
        snippet = snippet.rsplit(" ", 1)[0] + "..."
    return Listing(
        offer_id=product.offer_id,
        title=product.title,
        store=product.store,
        price_cents=price_cents,
        url=product.url,
        rating=product.rating,
        review_count=product.review_count,
        sponsored=sponsored,
        snippet=snippet,
        image_url=product.image_url,
    )


# --- Command line ------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m steward.shopping.index")
    commands = parser.add_subparsers(dest="command", required=True)
    b = commands.add_parser("build", help="build an index from capture folders")
    b.add_argument("captures", nargs="+", type=Path)
    b.add_argument("--out", type=Path, required=True)
    s = commands.add_parser("search", help="search a built index")
    s.add_argument("index", type=Path)
    s.add_argument("query")
    s.add_argument("--max-price", type=int, dest="max_price_cents")
    s.add_argument("--store")
    s.add_argument("--sort", choices=["relevance", "price"], default="relevance")
    s.add_argument("--page", type=int, default=1)
    args = parser.parse_args(argv)

    if args.command == "build":
        print(json.dumps(build(args.captures, args.out), indent=2))
        return 0
    try:
        index = CatalogIndex(args.index)
    except FileNotFoundError as e:
        print(e, file=sys.stderr)
        return 1
    try:
        found = index.search(args.query, args.max_price_cents, args.store, args.sort, args.page)
    except ServiceError as e:
        print(e, file=sys.stderr)
        return 1
    for x in found.listings:
        print(f"{x.price_cents / 100:>9.2f}  {x.offer_id}  {x.store:<24}  {x.title}")
    if found.has_more:
        print(f"(more: --page {found.page + 1})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
