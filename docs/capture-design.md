# The capture command (S5): design

**Status:** built (branch `k/S5-capture`), Dec 8, 2026; the defaults follow §8's recommendations. **Author:** Kevin
(drafted with Claude). Part of `docs/shopping-design.md` (§6.4,
§8.2, decision D2). Code goes in `src/steward/shopping/capture.py`.

## In one paragraph

The benchmark runs offline, on a frozen index of real products (`data/index/<name>/catalog.db`). The capture
command is how real shopping gets into that index. Given a few real errands, it runs the searches a shopper would
run on Google Shopping, follows the results to the stores' own product pages, reads each page into a `Product`,
and saves all of it, dated, under `data/captures/<id>/`. Pranav's index builder then turns one or more captures
into an index, and tasks are written against that index. Without captures, the index only holds test fixtures,
so no real task can be built, the probe can't compare frozen with live, and the live check has nothing to grade
against.

## 1. Why we need it

**The live web doesn't stay still.** A task needs one right answer that stays right: "the cheapest 65W two-port
charger under $40 was X at store Y". Prices, stock and listings change daily, so a task graded against the live
web would change its answer from week to week. A capture freezes one day of real shopping. Tasks built on it can
be rerun next month and graded the same way.

**Realism has to come from somewhere.** The midpoint stores were hand-written and too easy (31 of 36 passed). The
difficulty we want comes from real catalogs: near-duplicates, specs buried in descriptions, the same product at
four stores with different shipping. A capture brings that in from real stores instead of us inventing it.

**Every answer needs a source.** A task says "the right product is `o-3f9c…`". The capture records which search
found it, which page it was read from, when, and how (Shopify data, structured data, or a model reading the
text). If someone asks why that's the right answer, the capture shows it.

**It's the bridge between the two tracks.** The same search and page-reading code serves the live chat and the
capture. So the frozen benchmark sees exactly what the live agent would have seen on that day. That's what lets
the probe (S13) and the live check (S14) compare the two.

## 2. Where it sits

```
 data/errands/*.yaml          real errands (S11): request, constraints, searches, what was bought
        │
        ▼
 python -m steward.shopping.capture      ◀── this design (S5)
   SerpApi search ─▶ store links ─▶ PageReader ─▶ Product        (shopping/live/: S2, S3)
   (policy reader, S4, later)  (Shopify catalog pulls, optional)
        │
        ▼
 data/captures/<id>/          dated, committed to the repo (D2)
        │
        ▼
 python -m steward.shopping.index build data/captures/<id> … --out data/index/<name>      (S7, Pranav)
        │
        ▼
 data/index/<name>/catalog.db  ─▶  catalog store (S8)  ─▶  tasks (S12)  ─▶  runs (S15)
                               ─▶  probe (S13), live check (S14)
```

## 3. What one run does

Input: one or more errand files (Pranav's template, one errand per file). For each errand:

1. **Read the errand.** Its `searches` (the 3 to 5 things you typed), and, if you bought something, the
   product's `url`.
2. **Search.** Each search goes to Google Shopping through SerpApi: one billed search each, cached for the day.
   Optionally, a model writes a few extra phrasings of the request (`--variations`, off by default; see §8).
3. **Pick listings.** The top `--listings` results per search (default 10), merged across searches by Google's
   product id, so the same product found by two searches is followed once.
4. **Find the stores.** Most listings carry no store link (your smoke test: 40 of 40). For those, one more billed
   call asks Google for the product's offers, which list several stores with links. All of those stores are kept,
   not just the one in the listing, because the same product at several stores is exactly what the
   best-total-across-stores tasks (F2) need.
5. **Read the pages.** Each store link goes through `PageReader`: Shopify JSON, then structured data, then (only
   with `--read-text`) a model reading the page text. No SerpApi cost; one request a second per store, and
   robots.txt is respected. Pages that refuse or can't be read are logged, not retried.
6. **Read the bought item.** If the errand has a `bought.url`, that page is read too, so the item you actually
   chose is always in the index. It anchors the errand's right answer.
7. **Pull catalogs (optional).** With `--catalogs`, each Shopify store met is also pulled whole
   (`/products.json`, 250 at a time, stopping at `--catalog-cap`, default 2,000 products). This is free and is the
   cheapest way to get realistic near-duplicates into the index, but it's the biggest part on disk (§7).
8. **Write as it goes.** Each product page is written when it's read, so a crash loses at most one page. A
   finished errand is marked done in the manifest, and rerunning the same command skips it.

Store policies (returns, shipping) come from the policy reader (S4, §12): pass `--policies`, or read them
afterwards into a policies-only capture. Stores without a policy file get the index's default, marked unverified
and listed in its manifest, and a later capture's policy files replace earlier ones when an index is built from
several captures.

## 4. What it writes

The layout is what Pranav's index builder reads today (`shopping/index.py`), plus the raw files it ignores:

```
data/captures/2026-12-08-kevin-a/
  manifest.json            id, date, git commit, provider, options, per-errand status, counts, sizes, costs
  errands.jsonl            per errand: its queries, the offer_ids each query surfaced, the bought item's offer_id
  searches.jsonl.gz        every search and offers call: request, time, raw response (key removed), listings
  pages/<offer_id>.json    {"product": {...}, "source": {...}, "notes": [...], "listing": {...}}
  pages/<offer_id>.html.gz the raw page (or JSON) it was read from
  catalogs/<domain>.jsonl  one product per line, from a store's full catalog (with --catalogs)
  policies/<domain>.json   {"policy": {...}}  (once S4 exists)
  failures.jsonl           every page that couldn't be read, and why
```

- **`errands.jsonl` is new and small, but it's what makes tasks easy to build.** It records which products each
  real search turned up, in what order, and which one you bought. A task generator (S12) starts from it.
- **Raw files are gzipped;** parsed files are plain JSON, since the index reads them directly.
- **Catalogs are the one size question.** The index reads `catalogs/*.jsonl` uncompressed. A 2,000-product catalog
  is a few MB. If captures grow, the index should also read `*.jsonl.gz`, a two-line change in Pranav's
  `_read_products` (his call). Until then catalogs are written plain, and `data/README.md` gets corrected to match.

## 5. Turning what was read into index products

The live code keeps unknowns unknown (`LiveProduct`); the index needs complete `Product`s. The capture converts
each one and records what it had to assume:

| Live (`LiveProduct`) | In the capture (`Product`) | Why |
|---|---|---|
| `store`: the listing's name ("Target") | `store`: the page's domain (`target.com`) | The index keys stores by domain; the name goes in `listing` |
| `offer_id` from the live session | `ids.offer_id(domain, store's product id)` | Stable across captures (Pranav's `ids.py`); the store's id is the Shopify id, the page's sku or productID, else the URL path |
| `available: None` (stock not shown) | `available: true`, and `notes` says "stock not shown" | `Product` needs a yes or no; tasks shouldn't plant stock answers on these |
| `policy: None` | left out | The index sets the store's policy (S4's file, or the unverified default) |
| `notes` | kept beside the product in the page file | The index ignores it; generators and reviewers read it |
| `source` (how it was read) | kept, plus `raw_sha256` of the saved raw file | Provenance for every answer |
| A page read by a model (`--read-text`) | written, marked `extracted_by: llm` | Tasks don't use model-read fields as right answers unless a person checked them |

The live chat's offer ids (`of-…`) and the capture's (`o-…`) differ today. A small follow-up switches the live
backend to `ids.offer_id`, so the same product has one id in both tracks; the probe needs that.

## 6. Running it

```
uv run --env-file .env python -m steward.shopping.capture data/errands/kevin-*.yaml \
    --id 2026-12-08-kevin-a [--listings 10] [--variations 0] [--catalogs] [--catalog-cap 2000] \
    [--read-text] [--budget 300] [--dry-run]
```

- `--dry-run` prints the plan and its cost estimate (searches, offers calls, pages) without spending anything.
- `--provider serpapi|serper|searchapi|auto` (default: `STEWARD_SEARCH_PROVIDER`, `shopping/live/providers.py`).
  On Serper and SearchAPI.io a listing without a store link costs one web search for the store's page instead
  of Google's offers. The manifest records `provider` and `billed_by_provider`; `--dry-run` needs no key.
- `--budget` (default 300) stops before the next billed search call (any provider) once that many have been used in this run;
  rerun to continue. The manifest keeps the running total across runs (`serpapi_billed`).
- `--out-root` (default `data/captures`) is where the capture's folder goes; tests point it elsewhere.
- Resuming with different options (other than `--budget`) is refused: use a new `--id` instead.
- Rerunning the same `--id` resumes: finished errands are skipped, cached searches cost nothing that day.
- At the end it prints a summary: products and stores per errand, pages that failed and why, SerpApi calls used,
  and the capture's size on disk. Then:
  `python -m steward.shopping.index build data/captures/2026-12-08-kevin-a --out data/index/v1`
- Commit and push the capture as soon as it's checked (rule 4 in `data/README.md`).

## 7. Budget

Rough numbers per errand, at the defaults (4 searches, 10 listings each, about 20 distinct products):

| | Per errand | 30 errands |
|---|---|---|
| SerpApi calls (searches + offers lookups) | about 24 | about 720 |
| Store pages read | 60 to 120 | 2,000 to 3,500 |
| Time (pages at one a second per store, plus robots.txt) | 2 to 4 minutes | 1 to 2 hours, resumable |
| Disk without catalogs | 5 to 15 MB | 150 to 450 MB |
| Disk with catalogs (2,000-product cap) | up to tens of MB more per new store | the main risk to the 1 GB guideline |

Check your SerpApi plan's monthly searches before a full run; `--dry-run` gives the exact count first. For the
probe (S13), 5 errands is about 120 calls.

## 8. Choices to make

| # | Choice | Recommendation |
|---|---|---|
| C1 | Model-written extra searches (`--variations`) | Off for the first capture. The index search runs over everything captured, so other phrasings still find products; turn it on only if the probe shows the index missing things agents search for |
| C2 | Listings followed per search | 10. Raising it mostly adds weaker matches and SerpApi calls |
| C3 | Full Shopify catalogs | On, capped at 2,000 per store, for the benchmark captures; off for the probe capture, to keep it small and fast |
| C4 | Pages with no stock shown | Keep them, marked; generators avoid planting stock-based answers on them |
| C5 | Reading page text with a model (`--read-text`) | Off at first: Shopify and structured data cover many stores, and model-read fields can't be right answers anyway |
| C6 | Compressing catalogs | Plain for now; ask Pranav to accept `.jsonl.gz` if captures pass a few hundred MB |

## 9. Privacy, politeness and terms

- **Nothing personal is ever written.** The capture command doesn't use the Wallet, Crossmint or Stytch at all,
  and errands must not contain addresses or card details (the template says so). The SerpApi key is removed from
  every saved response, as the search cache already does.
- **Polite fetching** is the page reader's: robots.txt per RFC 9309, one request a second per store, public
  https only, redirects checked, the project's own user agent.
- **Search volume stays low** (hundreds of SerpApi calls), and the data is for this project only (D1, D2).

## 10. How it's checked

- **Unit tests with no network:** a fake SerpApi and fake store pages (the fixtures from S2 and S3) run one errand
  end to end. The tests check the layout above, that the index builder accepts the capture, that resuming skips
  finished errands, that the budget stops billed calls, that the key never appears in any file, and the
  `LiveProduct` to `Product` conversion in §5.
- **A real smoke run:** one of your errands with `--budget 40`, then an index build and a few searches against
  it with `python -m steward.shopping.index search`.

## 11. What it unlocks, and what's next

1. **S5 itself** (about half a day): the command, the tests, and the `data/README.md` correction.
2. **First real capture:** the 5 probe errands (no catalogs). Then the first real index, `v1`.
3. **S13, the probe:** the same 5 errands, live in the chat and frozen on `v1`.
4. **S4, the policy reader**, then a policies-only capture, so tasks can rely on return and shipping terms.
5. **The benchmark capture:** all 30 errands, with catalogs, and index `v2` for task generation (S12).

**Not in this design:** recording live chat sessions into captures (it reuses the same writer, and comes with the
live check, S14), the store support log from S6, and Amazon.

## 12. Store policies (S4)

Return and shipping terms decide whole task families (F4 returns, F5 price adjustments, F2 totals with
shipping), so a task can only plant its answer at a store whose policy a person has checked.

**Reading** (`src/steward/shopping/live/policies.py`):
1. **Find the pages.** Shopify stores keep them at `/policies/refund-policy` and `/policies/shipping-policy`.
   Other stores link them from their home page: a link on the store's own site whose text or address mentions
   returns, refunds or exchanges, or shipping or delivery.
2. **Read them with a model,** one call per store. It records only what the pages state, each field with a short
   quote. The page text is data to it, never instructions.
3. **Fill a `StorePolicy`.** The shared model has defaults (30-day returns, 3 to 7 days' delivery); any field the
   pages didn't state keeps its default and is listed in `unknown`, so a default is never mistaken for a fact.
   Impossible values (a 900-day window, a 150% fee) are dropped with a note.

**Written** to `policies/<domain>.json`: `policy` (all the index reads), plus `sources` (URL, time, sha256 of each
page, saved beside it as `<domain>.<kind>.html.gz`), `unknown`, `quotes` and `notes`.

**Commands** (`python -m steward.shopping.policies`):
- `read data/captures/<id> --id <new-id>` reads every store with a page in that capture into a policies-only
  capture (`--dry-run` lists the stores first). Build the index from both, oldest first:
  `python -m steward.shopping.index build data/captures/<id> data/captures/<new-id> --out data/index/<name>`.
- `show data/captures/<id>`: one line per store: return window, free-shipping threshold, checked or not.
- `verify data/captures/<id> --by <name>`: each unchecked policy beside its quotes; confirm, fix fields
  (`returns.window_days=21`, `shipping.free_over_cents=$50`), or skip. A confirmed policy gets `verified_by`.

Verify before building the index you'll pin in tasks, since editing a policy file after the build doesn't change
that index.
