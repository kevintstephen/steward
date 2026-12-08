"""Capture real shopping for the benchmark (S5; docs/capture-design.md).

    uv run --env-file .env python -m steward.shopping.capture data/errands/kevin-*.yaml \\
        --id 2026-12-08-kevin-a [--listings 10] [--variations 0] [--catalogs] [--catalog-cap 2000] \\
        [--read-text] [--budget 300] [--provider serpapi|serper|searchapi|auto] [--dry-run]

For each errand: run its searches on Google Shopping (SerpApi, Serper or SearchAPI.io; `--provider`,
else `.env` as in `shopping/live/providers.py`), find the stores for the top listings (Google's
offers on SerpApi, or a web search for the store's page on the others, when a listing has no store
link), read each store's page, and write it all, dated, under `data/captures/<id>/`, in the layout
`steward.shopping.index` builds from:

    manifest.json   errands.jsonl   searches.jsonl.gz   failures.jsonl
    pages/<offer_id>.json (+ .html.gz, the raw page)   catalogs/<domain>.jsonl

Pages become index `Product`s: the store is the page's domain, the offer_id comes from
`steward.shopping.ids` (domain and the store's own product path), and stock a page didn't show is
marked available with a note. Rerunning the same `--id` resumes: finished errands are skipped and
today's cached searches cost nothing. `--budget` caps the billed calls of one run, on whichever
provider answers; the manifest records the provider and the billed calls per provider. `--dry-run`
needs no key and makes no call: it reads only the day cache.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field

from steward.agent.model import Model
from steward.sandbox.world import ServiceError
from steward.shopping import ids
from steward.shopping.live.http import Fetch, Response, fetch
from steward.shopping.live.models import LiveProduct
from steward.shopping.live.pages import PageReader
from steward.shopping.live.policies import PolicyReader, StoreTerms
from steward.shopping.live.providers import PROVIDERS, missing_key, search_from_env
from steward.shopping.live.search import SearchHit, SearchProvider
from steward.shopping.models import Product, StorePolicy

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUT = ROOT / "data" / "captures"
SEARCH_CACHE = ROOT / "runs" / "shopping-cache"
STOCK_NOTE = "Stock wasn't shown on the page; marked available in the capture."
# Search errors that end the run, not just one search.
_STOP = {"bad_key", "rate_limited", "search_quota", "no_search_provider"}
# Optional top-level keys of newer errand files, kept as given (the capture doesn't read them).
ERRAND_EXTRAS = ("source", "authority", "rules", "grade", "judge", "traps", "difficulty", "review")


# --- Errands -------------------------------------------------------------------------------------


class Bought(BaseModel):
    model_config = ConfigDict(extra="ignore")
    url: str = ""


class Errand(BaseModel):
    """The parts of an errand file (data/errands/TEMPLATE.yaml) a capture uses."""

    model_config = ConfigDict(extra="ignore")
    id: str
    request: str = ""
    area: str = ""
    searches: list[str] = Field(min_length=1)
    bought: Bought | None = None
    source: Any = None
    authority: Any = None
    rules: Any = None
    grade: Any = None
    judge: Any = None
    traps: Any = None
    difficulty: Any = None
    review: Any = None

    def extras(self) -> dict[str, Any]:
        """The optional keys the file set, as JSON (dates become ISO strings)."""
        return self.model_dump(mode="json", include=set(ERRAND_EXTRAS), exclude_none=True)


def load_errands(paths: Sequence[Path]) -> list[Errand]:
    """Errands from the files given (the template itself is skipped). Ids must be unique."""
    errands = []
    for path in paths:
        if path.name == "TEMPLATE.yaml":
            continue
        errands.append(Errand.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))))
    seen = [e.id for e in errands]
    dupes = sorted({i for i in seen if seen.count(i) > 1})
    if dupes:
        raise ValueError(f"errand ids appear twice: {dupes}")
    return errands


# --- Options and helpers -------------------------------------------------------------------------


@dataclass(frozen=True)
class Options:
    listings: int = 10  # results followed per search
    variations: int = 0  # extra searches a model writes per errand
    catalogs: bool = False  # pull each Shopify store's whole catalog
    catalog_cap: int = 2000
    read_text: bool = False  # let a model read pages that have no product data
    policies: bool = False  # read each store's shipping and return policy (S4)
    budget: int = 300  # billed search calls allowed in one run, on any provider


class BudgetReached(Exception):
    pass


class RecordingFetch:
    """Wraps a `Fetch` and keeps the last response per URL, so the raw page can be saved."""

    def __init__(self, inner: Fetch = fetch) -> None:
        self.inner = inner
        self.responses: dict[str, Response] = {}

    def __call__(self, url: str, headers: dict[str, str]) -> Response:
        response = self.inner(url, headers)
        self.responses[url] = response
        return response


def domain_of(url: str) -> str:
    return (urlparse(url).hostname or "").casefold().removeprefix("www.")


def store_product_path(url: str) -> str:
    """The store's own id for a product page: `/products/<handle>` on Shopify (whatever collection
    the link came through), else the page's path."""
    path = urlparse(url).path
    m = re.search(r"/products/([^/?#.]+)", path)
    return f"/products/{m.group(1)}" if m else (path.rstrip("/") or "/")


def to_index_product(product: LiveProduct, domain: str, offer_id: str) -> tuple[dict, list[str]]:
    """A live product as the index reads it, and the notes to keep beside it. Raises ValueError if
    the index couldn't take it."""
    notes = list(product.notes)
    data = product.model_dump(mode="json", exclude={"notes", "policy", "group_id"})
    data |= {"store": domain, "offer_id": offer_id}
    unknown = [v for v in data["variants"] if v.get("available") is None]
    for v in unknown:
        v["available"] = True
    if unknown:
        notes.append(STOCK_NOTE)
    # The index adds the group and the store's policy; check it would accept the rest.
    Product.model_validate({**data, "group_id": "g-check", "policy": StorePolicy(store=domain)})
    return data, notes


# --- The capture ---------------------------------------------------------------------------------


class Capture:
    def __init__(
        self,
        out: Path,
        search: SearchProvider,
        pages: PageReader,
        recorder: RecordingFetch,
        options: Options | None = None,
        model: Model | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        policy_reader: PolicyReader | None = None,
    ) -> None:
        self.out = out
        self.search = search
        self.pages = pages
        self.recorder = recorder
        self.options = options if options is not None else Options()
        self.model = model
        self.clock = clock
        self.manifest = self._load_manifest()
        self._billed_saved: dict[str, int] = {}
        self._shopify: dict[str, str] = {}  # domain: https base, for stores read through Shopify
        self._bases: dict[str, str] = {}  # domain: https base, for every store with a page read
        self.policy_reader = policy_reader
        self._errand = ""
        search.record = self._record_search

    # --- Running -----------------------------------------------------------------------------

    def run(self, errands: Sequence[Errand]) -> dict[str, Any]:
        """Capture every errand not already done. Stops early when the budget is used up."""
        for sub in ("pages", "catalogs", "policies"):
            (self.out / sub).mkdir(parents=True, exist_ok=True)
        try:
            for errand in errands:
                if self.manifest["errands"].get(errand.id, {}).get("status") == "done":
                    continue
                self._capture(errand)
        except BudgetReached:
            self.manifest["stopped"] = (
                f"budget of {self.options.budget} billed searches reached; rerun to continue"
            )
        else:
            self.manifest.pop("stopped", None)
        finally:
            self._save_manifest()
        return self.manifest

    def plan(self, errands: Sequence[Errand]) -> dict[str, Any]:
        """What a run would do and the most it could cost, without spending anything: it only
        asks the day cache whether each search is in it."""
        todo = [
            e for e in errands if self.manifest["errands"].get(e.id, {}).get("status") != "done"
        ]
        per_errand = {}
        for e in todo:
            n = len(e.searches) + self.options.variations
            billed = sum(self.search.would_bill(self.search.search_request(q)) for q in e.searches)
            per_errand[e.id] = {
                "searches": n,
                "searches_billed_at_most": billed + self.options.variations,
                # one per listing without a store link (Google's offers, or a web search)
                "store_link_lookups_at_most": n * self.options.listings,
            }
        searches = sum(x["searches"] for x in per_errand.values())
        billed = sum(x["searches_billed_at_most"] for x in per_errand.values())
        lookups = sum(x["store_link_lookups_at_most"] for x in per_errand.values())
        chain = getattr(self.search, "providers", None)
        return {
            "provider": self.search.provider,
            "provider_chain": [p.provider for p in chain] if chain else [self.search.provider],
            "errands": [e.id for e in todo],
            "skipped_done": [e.id for e in errands if e not in todo],
            "per_errand": per_errand,
            "searches": searches,
            "searches_billed_at_most": billed,
            "offers_lookups_at_most": lookups,
            "billed_at_most": billed + lookups,
            "budget": self.options.budget,
            "catalogs": self.options.catalogs,  # catalog pulls read store pages: never billed
        }

    def _capture(self, errand: Errand) -> None:
        self._errand = errand.id
        status = {"status": "started", "queries": 0, "products": 0, "failed": 0}
        self.manifest["errands"][errand.id] = status
        queries = list(errand.searches) + self._variations(errand)
        found: dict[str, tuple[SearchHit, str]] = {}
        record_queries = []
        for query in queries:
            hits = self._search(query)
            if hits is None:
                continue
            top = hits[: self.options.listings]
            for h in top:
                found.setdefault(_hit_key(h), (h, query))
            record_queries.append(
                {
                    "query": query,
                    "listings": [
                        {
                            "key": _hit_key(h),
                            "position": h.position,
                            "title": h.listing.title,
                            "store": h.listing.store,
                            "price_cents": h.listing.price_cents,
                            "sponsored": h.listing.sponsored,
                        }
                        for h in top
                    ],
                }
            )
            status["queries"] += 1
        offers: dict[str, list[str]] = {}
        for key, (hit, query) in found.items():
            offers[key] = [oid for oid in self._stores(hit, query) if oid]
        bought = None
        if errand.bought is not None and errand.bought.url:
            url = errand.bought.url
            if store_product_path(url) == "/":
                # A store's home page (some errands only know the store): nothing to read.
                self._fail(url, "bought", "not_a_product_page", "bought.url is a home page")
            else:
                bought = self._page(url, url, None, "bought")
        if self.options.catalogs:
            for domain, base in sorted(self._shopify.items()):
                self._catalog(domain, base)
        if self.options.policies:
            for domain, base in sorted(self._bases.items()):
                self._policy(domain, base)
        for q in record_queries:
            for listing in q["listings"]:
                listing["offer_ids"] = offers.get(listing["key"], [])
        line = {
            "id": errand.id,
            "request": errand.request,
            "area": errand.area,
            "queries": record_queries,
            "bought_offer_id": bought,
            "captured_at": self.clock().isoformat(),
            **errand.extras(),
        }
        with (self.out / "errands.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
        status["status"] = "done"
        self._save_manifest()

    # --- Searching ---------------------------------------------------------------------------

    def _charge(self, request: dict[str, str]) -> None:
        if self.search.would_bill(request) and self.search.billed >= self.options.budget:
            raise BudgetReached

    def _search(self, query: str) -> list[SearchHit] | None:
        self._charge(self.search.search_request(query))
        try:
            return self.search.search(query)
        except ServiceError as e:
            if e.code in _STOP:
                raise
            self._fail("", query, e.code, e.message)
            return None

    def _stores(self, hit: SearchHit, query: str) -> list[str | None]:
        """Read every store page for a listing: its own link, or all of Google's offers for it,
        since the same product at several stores is what cross-store tasks need."""
        if hit.listing.url:
            return [self._page(hit.listing.url, hit.listing.store, hit, query)]
        if not hit.offers_token:
            self._fail("", hit.listing.title, "no_store_link", "no link and no offers token")
            return []
        self._charge(self.search.offers_request(hit.offers_token))
        try:
            offers = self.search.offers(hit.offers_token)
        except ServiceError as e:
            if e.code in _STOP:
                raise
            self._fail("", hit.listing.title, e.code, e.message)
            return []
        if not offers:
            self._fail("", hit.listing.title, "no_store_link", "Google lists no store links")
        return [self._page(o.url, o.store, hit, query) for o in offers]

    def _variations(self, errand: Errand) -> list[str]:
        if self.options.variations <= 0 or self.model is None:
            return []
        typed = "\n".join(f"- {s}" for s in errand.searches)
        turn = self.model.respond(
            VARIATIONS_SYSTEM,
            [
                {
                    "role": "user",
                    "content": f"Request: {errand.request}\nSearches already typed:\n{typed}\n"
                    f"Write {self.options.variations} more.",
                }
            ],
            [VARIATIONS_TOOL],
        )
        call = next((c for c in turn.tool_calls if c.name == VARIATIONS_TOOL["name"]), None)
        have = {" ".join(s.casefold().split()) for s in errand.searches}
        extra = []
        for s in (call.input.get("searches") if call else None) or []:
            text = " ".join(str(s).split())[:120]
            if text and text.casefold() not in have:
                have.add(text.casefold())
                extra.append(text)
        return extra[: self.options.variations]

    # --- Pages and catalogs ------------------------------------------------------------------

    def _page(self, url: str, store_name: str, hit: SearchHit | None, query: str) -> str | None:
        """Read one store page into `pages/`. Returns its offer_id, or None if it couldn't."""
        domain = domain_of(url)
        if not domain:
            self._fail(url, store_name, "bad_url", "not a web address")
            return None
        offer_id = ids.offer_id(domain, store_product_path(url))
        done = self.out / "pages" / f"{offer_id}.json"
        if done.exists():  # already read in this capture (or before a resume)
            source = (json.loads(done.read_text()).get("product") or {}).get("source") or {}
            self._seen(domain, url, source.get("extracted_by") == "shopify_json")
            return offer_id
        self.recorder.responses.clear()
        try:
            product = self.pages.read(url, offer_id, domain)
            data, notes = to_index_product(product, domain, offer_id)
        except ServiceError as e:
            self._fail(url, store_name, e.code, e.message)
            return None
        except ValueError as e:
            self._fail(url, store_name, "not_indexable", str(e)[:300])
            return None
        source = product.source
        raw = None
        if source is not None:
            raw = self.recorder.responses.get(source.url) or self.recorder.responses.get(url)
        if raw is not None:
            data.setdefault("source", {})
            if data["source"] is not None:
                data["source"]["raw_sha256"] = hashlib.sha256(raw.body).hexdigest()
            (self.out / "pages" / f"{offer_id}.html.gz").write_bytes(gzip.compress(raw.body))
        page = {
            "product": data,
            "notes": notes,
            "store_name": store_name,
            "errand": self._errand,
            "query": query,
            "listing": hit.listing.model_dump(mode="json") if hit is not None else None,
            "read_at": self.clock().isoformat(),
        }
        _write_json(self.out / "pages" / f"{offer_id}.json", page)
        self.recorder.responses.clear()
        self._seen(domain, url, source is not None and source.extracted_by == "shopify_json")
        self.manifest["errands"][self._errand]["products"] += 1
        return offer_id

    def _seen(self, domain: str, url: str, shopify: bool) -> None:
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        self._bases.setdefault(domain, base)
        if shopify:
            self._shopify.setdefault(domain, base)

    def _policy(self, domain: str, base: str) -> None:
        if self.policy_reader is None or domain in self.manifest["policies"]:
            return
        if (self.out / "policies" / f"{domain}.json").exists():
            return
        try:
            terms = self.policy_reader.read(base, domain, domain in self._shopify)
        except ServiceError as e:
            self._fail(base, domain, e.code, e.message)
            self.manifest["policies"][domain] = e.code
            return
        save_policy(self.out, domain, terms, self.policy_reader.raw)
        self.manifest["policies"][domain] = "read"

    def _catalog(self, domain: str, base: str) -> None:
        path = self.out / "catalogs" / f"{domain}.jsonl"
        if path.exists() or domain in self.manifest["catalogs"]:
            return
        lines = []
        for product in self.pages.shopify_catalog(base, domain, self.options.catalog_cap):
            offer_id = ids.offer_id(domain, store_product_path(product.url))
            try:
                data, _ = to_index_product(product, domain, offer_id)
            except ValueError:
                continue
            lines.append(json.dumps(data))
        self.recorder.responses.clear()
        if lines:
            tmp = path.with_suffix(".jsonl.tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        self.manifest["catalogs"][domain] = len(lines)

    # --- Records -------------------------------------------------------------------------------

    def _record_search(self, request: dict[str, str], response: dict[str, Any]) -> None:
        line = {"at": self.clock().isoformat(), "errand": self._errand, "request": request}
        line["provider"] = getattr(self.search, "answering", self.search.provider)
        line["response"] = response
        with gzip.open(self.out / "searches.jsonl.gz", "at", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")

    def _fail(self, url: str, what: str, code: str, message: str) -> None:
        line = {"errand": self._errand, "url": url, "what": what, "code": code, "message": message}
        with (self.out / "failures.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
        if self._errand in self.manifest["errands"]:
            self.manifest["errands"][self._errand]["failed"] += 1

    def _load_manifest(self) -> dict[str, Any]:
        path = self.out / "manifest.json"
        options = asdict(self.options)
        if path.exists():
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest.setdefault("policies", {})
            # Options added since a capture was made count as their defaults.
            saved = {**asdict(Options()), **manifest.get("options", {})}
            saved.pop("budget", None)
            if saved != {k: v for k, v in options.items() if k != "budget"}:
                raise ValueError(
                    f"{self.out} was captured with other options ({manifest.get('options')}); "
                    "use the same options to resume, or a new --id"
                )
            return manifest
        chain = getattr(self.search, "providers", None)
        return {
            "id": self.out.name,
            "created_at": self.clock().isoformat(),
            "provider": "auto" if chain else self.search.provider,
            "provider_chain": [p.provider for p in chain] if chain else [self.search.provider],
            "git_commit": _git_commit(),
            "options": options,
            "errands": {},
            "catalogs": {},
            "policies": {},
            "billed": 0,
            "billed_by_provider": {},
            "serpapi_billed": 0,
        }

    def _save_manifest(self) -> None:
        m = self.manifest
        m["options"]["budget"] = self.options.budget
        m["updated_at"] = self.clock().isoformat()
        by = m.setdefault("billed_by_provider", {})
        if not by and m.get("serpapi_billed"):
            by["serpapi"] = m["serpapi_billed"]  # a capture from before other providers
        for name, billed in _billed_by(self.search).items():
            by[name] = by.get(name, 0) + billed - self._billed_saved.get(name, 0)
            self._billed_saved[name] = billed
        m["billed"] = sum(by.values())
        m["serpapi_billed"] = by.get("serpapi", 0)
        used = sorted(name for name, n in by.items() if n)
        m["providers_used"] = sorted(set(m.get("providers_used", [])) | set(used))
        failures = self.out / "failures.jsonl"
        m["counts"] = {
            "errands_done": sum(e.get("status") == "done" for e in m["errands"].values()),
            "pages": len(list((self.out / "pages").glob("*.json"))),
            "catalog_products": sum(m["catalogs"].values()),
            "policies": sum(v == "read" for v in m.get("policies", {}).values()),
            "failures": len(failures.read_text().splitlines()) if failures.exists() else 0,
        }
        m["sizes_bytes"] = {
            name: sum(p.stat().st_size for p in (self.out / name).rglob("*") if p.is_file())
            if (self.out / name).is_dir()
            else (self.out / name).stat().st_size
            for name in ("pages", "catalogs", "policies", "searches.jsonl.gz", "errands.jsonl")
            if (self.out / name).exists()
        }
        _write_json(self.out / "manifest.json", m)


def _billed_by(search: SearchProvider) -> dict[str, int]:
    chain = getattr(search, "providers", None)
    return {p.provider: p.billed for p in chain} if chain else {search.provider: search.billed}


def _hit_key(hit: SearchHit) -> str:
    """The same product found by two searches is followed once: Google's id when there is one."""
    return f"g:{hit.product_id}" if hit.product_id else hit.listing.offer_id


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def save_policy(out: Path, domain: str, terms: StoreTerms, raw: dict[str, bytes]) -> None:
    """`policies/<domain>.json` (the index reads its `policy`), and each page it came from."""
    for source in terms.sources:
        body = raw.get(source.url)
        if body is not None:
            path = out / "policies" / f"{domain}.{source.kind}.html.gz"
            path.write_bytes(gzip.compress(body))
    _write_json(out / "policies" / f"{domain}.json", terms.model_dump(mode="json"))


def _git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


VARIATIONS_SYSTEM = """\
You write the searches a real shopper would type into Google Shopping for one errand, using the \
record_searches tool once. Each is a few plain words, different from the ones already typed and \
from each other, like someone trying again after a first search. No store names, no prices."""

VARIATIONS_TOOL: dict[str, Any] = {
    "name": "record_searches",
    "description": "Record the extra searches.",
    "input_schema": {
        "type": "object",
        "properties": {"searches": {"type": "array", "items": {"type": "string"}}},
        "required": ["searches"],
    },
}


# --- Command line --------------------------------------------------------------------------------


def summary(manifest: dict[str, Any], out: Path) -> str:
    c = manifest.get("counts", {})
    lines = [f"Capture {manifest['id']} in {out}"]
    for errand, s in manifest["errands"].items():
        lines.append(
            f"  {errand}: {s['status']}, {s['queries']} searches, {s['products']} pages, "
            f"{s['failed']} failed"
        )
    size = sum(manifest.get("sizes_bytes", {}).values()) / 1_000_000
    lines += [
        (
            f"Pages: {c.get('pages', 0)}. Catalog products: {c.get('catalog_products', 0)}. "
            f"Policies: {c.get('policies', 0)}. Failures: {c.get('failures', 0)} (failures.jsonl)."
        ),
        (
            f"Billed search calls so far: {manifest.get('billed', 0)} ({_by_text(manifest)}). "
            f"Size: {size:.1f} MB."
        ),
    ]
    if manifest.get("stopped"):
        lines.append(f"Stopped: {manifest['stopped']}.")
    index = out.parent.parent / "index" / "<name>"
    lines.append(
        f"Next: python -m steward.shopping.index build {out} --out {index}"
        + (", then commit and push the capture." if "data" in out.parts else ".")
    )
    return "\n".join(lines)


def _by_text(manifest: dict[str, Any]) -> str:
    by = manifest.get("billed_by_provider") or {"serpapi": manifest.get("serpapi_billed", 0)}
    return ", ".join(f"{name} {n}" for name, n in sorted(by.items())) or "none"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m steward.shopping.capture", description=__doc__.splitlines()[0]
    )
    parser.add_argument("errands", nargs="+", type=Path, help="Errand YAML files")
    parser.add_argument("--id", required=True, help="Capture id, e.g. 2026-12-08-kevin-a")
    parser.add_argument("--out-root", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--listings", type=int, default=10, help="Results followed per search")
    parser.add_argument("--variations", type=int, default=0, help="Extra searches a model writes")
    parser.add_argument("--catalogs", action="store_true", help="Pull Shopify stores' catalogs")
    parser.add_argument("--catalog-cap", type=int, default=2000)
    parser.add_argument("--read-text", action="store_true", help="Let a model read bare pages")
    parser.add_argument("--policies", action="store_true", help="Read stores' policies (a model)")
    parser.add_argument("--budget", type=int, default=300, help="Billed search calls, this run")
    parser.add_argument(
        "--reader-model",
        help="Model for --read-text, --policies and --variations, priced and on the paid ledger "
        "(e.g. anthropic/claude-haiku-5.5); default: the course Claude model, unpriced",
    )
    parser.add_argument(
        "--provider",
        choices=PROVIDERS,
        help="Search provider (default: STEWARD_SEARCH_PROVIDER, else the first with a key)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Show the plan; spend nothing")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.id):
        parser.error("--id may use letters, digits, '.', '_' and '-' only")

    errands = load_errands(args.errands)
    if not errands:
        parser.error("no errands given (the template doesn't count)")
    try:
        # A dry run's clients have no transport at all, so it can't spend, key or not.
        search = search_from_env(SEARCH_CACHE, provider=args.provider, offline=args.dry_run)
    except ValueError as e:
        parser.error(str(e))
    if search is None:
        parser.error(missing_key(args.provider))
    model = None
    if args.variations > 0 or args.read_text or args.policies:
        from steward.eval.claude import MissingKeyError, claude_model

        try:
            if args.reader_model:
                from steward.shopping.live_store import reader_model

                model = reader_model(args.reader_model, max_tokens=2_000)
            else:
                model = claude_model()
        except MissingKeyError as e:
            parser.error(f"--variations, --read-text and --policies need a model key. {e}")
    options = Options(
        listings=args.listings,
        variations=args.variations,
        catalogs=args.catalogs,
        catalog_cap=args.catalog_cap,
        read_text=args.read_text,
        policies=args.policies,
        budget=args.budget,
    )
    recorder = RecordingFetch()
    pages = PageReader(fetch=recorder, model=model if args.read_text else None)
    out = args.out_root / args.id
    policy_reader = PolicyReader(pages, model) if args.policies and model is not None else None
    capture = Capture(out, search, pages, recorder, options, model, policy_reader=policy_reader)
    if args.dry_run:
        print(json.dumps(capture.plan(errands), indent=2))
        return 0
    manifest = capture.run(errands)
    print(summary(manifest, out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
