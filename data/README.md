# Shopping data

Real errands, the captures made from them, and the frozen indexes the benchmark runs on
(`docs/shopping-design.md` §4, §7 and decision D2). They live in this private repo for now and move to
their own repo before this one is ever made public (see the end of this file).

## Layout

```
data/
  errands/           real errands that seed captures (start from TEMPLATE.yaml)
  recipes/<index>.yaml  what the task generators build on that index (S12)
  captures/<id>/     one capture run, written by the capture command (S5, docs/capture-design.md)
    manifest.json      capture id, date, search provider, git commit, options, counts, sizes, costs
    errands.jsonl      per errand: its queries, the products each surfaced, the bought item
    searches.jsonl.gz  every search: query, raw response, parsed listings
    pages/<offer_id>.json      one product page, parsed (raw page beside it as <offer_id>.html.gz)
    policies/<domain>.json     a store's policy and the quotes it was read from (S4); check with
                               python -m steward.shopping.policies verify
    catalogs/<domain>.jsonl    a store's full catalog, when pulled (plain: the index reads it as is)
    failures.jsonl     pages that couldn't be read, and why
  index/<name>/      a built index: python -m steward.shopping.index build ... --out data/index/<name>
    catalog.db
    manifest.json      capture ids, counts, and catalog.db's sha256
```

## Rules

1. **Never change an index a task pins.** Tasks pin `catalog.db`'s sha256, and the catalog store refuses any
   other file. New captures go into a new index (`v2`, `v3`, ...). Delete an old index only when no task pins it.
2. **Commit `catalog.db` itself.** Don't count on rebuilding it: a build on another computer may not come out
   byte for byte the same, and then every task pinning it stops running.
3. **Captures are add-only.** Make a new capture rather than editing an old one. Name them
   `<date>-<name>-<letter>`, for example `2026-12-08-kevin-a`.
4. **Stay under GitHub's limits.** GitHub blocks any file over 100 MB, caps a single push at 2 GB, and
   recommends repos stay under about 1 GB. So:
   - raw pages and raw search responses are gzipped (store catalogs stay plain until the index reads `.gz`);
   - full-catalog pulls stop at about 2,000 products per store;
   - push each capture as you make it, not several at once;
   - check growth with `du -sh data/captures data/index` and `git count-objects -vH`.
5. **Nothing personal.** No addresses, phone numbers, buyer profiles, card details, Crossmint or Stytch data,
   or API keys. The capture command strips them; check any file you add by hand.
6. **The store content belongs to the stores.** Use it for this project's research only, and keep it private.

## Moving it out later

Everything store-derived is under `data/captures/` and `data/index/`, so it can move in one step:

1. In a fresh clone, keep only those folders, with their history, and push that to a new private repo:
   `git filter-repo --path data/captures --path data/index` (`git filter-repo` is installed separately:
   `pip install git-filter-repo`).
2. Point the code at the new location (`STEWARD_INDEX_DIR` for indexes) and delete the folders here.

Deleting the folders doesn't remove them from this repo's history. Before making this repo public, rewrite its
history to drop them (`git filter-repo --invert-paths --path data/captures --path data/index`), force-push, and
have everyone clone again.
