# CommerceBench Live: real errands at real stores

The core benchmark runs in a simulated market, so every result is reproducible. The live track asks the question the
simulation can't: does the agent still shop well when the catalog is Google Shopping and the product pages are the
stores' own? Each live errand is an ordinary CommerceBench task whose store is `kind: live`, so the experiment runner,
compare, leaderboard and Braintrust upload all work on it unchanged. Checkout stays in the sandbox: nothing is
charged and no order reaches a store.

Results page: `results/live-v1/site/index.html` (open it in a browser; it needs no server).

## The pipeline

| Step | What happens | Code |
|---|---|---|
| 1. Errand | A YAML file: request, rules, stated and unstated constraints, `grade` checks, `judge` questions, traps, buy or recommend | `data/errands/*.yaml`, `TEMPLATE.yaml` |
| 2. Review | A stronger model scores each errand on realism, gradability, difficulty and clarity of authority, and lists fixes | `python -m steward.eval.errands_braintrust review` |
| 3. Task | The errand becomes a TaskSpec: persona, mandate with budget and approval threshold, `kind: live` store, scorers from `grade` | `python -m steward.tasks.live --out data/live-tasks` |
| 4. Run | The agent searches through the search-provider chain and reads the stores' pages; quote and checkout are sandboxed | `python -m steward.eval.experiment` |
| 5. Score | Scorers check the sandbox order (item name, store, total, quantity, nothing bought on a recommend errand) | `steward/tasks/live.py:scorers` |
| 6. Judge | A stronger model answers every constraint and judge question from the pages the agent saw, the order and the reply | `python -m steward.eval.errand_judge` |

The frozen twin of an errand (`frozen-<id>`) runs the same scorers on a `kind: catalog` store built from a capture
(`python -m steward.shopping.capture`, then `python -m steward.shopping.index build`). Running both tells us how much
of a live result is the model and how much is the day's search results.

## Commands (from the repo root)

Free:

```bash
uv run python -m steward.tasks.live data/errands/[ap]*.yaml --out data/live-tasks/live --date 2026-12-08
uv run python -m steward.eval.live_site results/live-v1/*/* --out results/live-v1/site
uv run --with braintrust==0.52.0 --env-file .env python -m steward.eval.errands_braintrust dataset data/errands
```

Paid (search credits and model calls; ask first):

```bash
STEWARD_SEARCH_PROVIDER=serper STEWARD_LIVE_READ_TEXT=anthropic/claude-haiku-5.5 \
    uv run --env-file .env python -m steward.eval.experiment data/live-tasks/live/dev --agent llm --model anthropic/claude-haiku-5.5 --k 1 --cost-cap 1.00 \
    --out results/live-v1/dev/haiku-5-5
uv run --env-file .env python -m steward.eval.errand_judge results/live-v1/dev/haiku-5-5 --cap 0.50
uv run --with braintrust==0.52.0 --env-file .env python -m steward.eval.errands_braintrust \
    experiment results/live-v1/dev/haiku-5-5 --tasks data/live-tasks
```

Rerunning an experiment with the same `--out` resumes from the saved episodes. Searches are cached under
`runs/shopping-cache`, so a rerun on the same day costs no search credits.

## Search providers

`STEWARD_SEARCH_PROVIDER` picks one of `serpapi`, `serper`, `searchapi` or `auto`. With `auto`, the chain in
`STEWARD_SEARCH_ORDER` (default `serpapi,serper,searchapi`) falls through to the next provider when one has no key,
is out of quota, or errors. `STEWARD_SERPAPI_MONTHLY_CAP` stops SerpApi at a count of this checkout's own calls, so
the account keeps a reserve for the demo.

## What the grade can and can't see

Scorers read only the order: the item's name (`"Title (option values)"`), its store and the total. That is enough
for size, model, count and price, and for "nothing bought" on a recommend errand. Constraints that live on the page
or in the reply (delivery date, a compatibility claim, whether a recommendation is sound) go to the errand judge,
which answers yes, no or unclear from the evidence alone. `judge_pass` needs every stated constraint and every
judge question to be yes. The two are reported side by side, never added.
The Live page splits the judge's verdicts into confirmed, unverified (nothing the agent saw settles it) and
contradicted, because a strict `judge_pass` can't tell an unreadable page from a wrong item.

## Known limits

- Some stores refuse automated page reads (Shopify answers HTTP 429 to the fetcher). We respect that and do not
  work around bot detection; the agent then has only the search listing, and the page reports the share of pages
  it could read.
- Many pages have no structured product data. `STEWARD_LIVE_READ_TEXT=<model id>` lets that model read
  the page's visible text instead (priced, on the paid ledger). Pages that draw their price with
  JavaScript (Target, TikTok Shop) stay unreadable. A link that opens a category or search page is
  noted as such.
- Frozen twins are not yet usable for real stores. A polite capture of five errands on Dec 8
  (`data/captures/2026-12-08-alex-live`, Serper, Haiku reading page text and policies) tried 183 product
  pages and froze 15 (per errand 7, 2, 0, 1, 2): 86 were refused by the store, 24 by robots.txt, 16 had no
  readable product data, 19 had no store link, and 17 failed when the network dropped. A frozen catalog
  that small measures the catalog, not the agent, so no frozen runs were made. Reproducible real-store
  results need store cooperation (product feeds or APIs) rather than more fetching.
- Live results drift with prices and stock. A live score is a dated observation; the frozen twin is the
  reproducible one.
- Errands from past purchases (`pranav-*`) can be stale; the authored errands (`authored-*`) are written for
  today's market and are the live benchmark proper.
- **Code scorers vs judge.** On the Dec 8 authored final board (`results/live-v1/final/`), Haiku and Sonnet
  already pass most **order scorers** (93% / 87%). `judge_pass` stays low (~0–13%) because many constraints need
  page text the fetcher never got. Treat the errand judge as **diagnostic** until human agreement is measured;
  do not use Live scorer pass rates alone as the hard shopping exam (see `docs/commercebench/HARD.md`).
- **Dated wording.** The `live-v1` runs used the agent prompt before #128, and their judge verdicts used the judge
  questions as they stood before that PR. Errands 01, 03 and 10 now also ask whether the reply states the total, and
  answer unclear when the reply names no date. A fact about the product, seller or returns still has to come from the
  pages or the order: the agent saying so in its reply doesn't count.
