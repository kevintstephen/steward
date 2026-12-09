# CommerceBench hard wave (v1.1)

How we raise difficulty without cloning easy F1/A1 tasks. Continuity board stays the **68** Core+Hard
tasks in `tasks/*/shop` (v1.0). New hard tasks are generated beside them from
`data/recipes/v2-hard.yaml` and published as a separate hard split.

## Strategy (locked)

1. **Synthetic hard wave is primary.** Live authored scorers already sit near ceiling (Haiku 93%,
   Sonnet 87% on the 15 authored errands in `results/live-v1/final/`). Live `judge_pass` (~0–13%) is a
   separate diagnostic axis, not a substitute for harder code-graded shopping.
2. **Do not grow to 200+ tasks at v1.0 difficulty.** Add ~30–50 harder tasks; gate on Sonnet landing
   about **20–70%** on the new medium+hard tiers (design G3 / S13).
3. **Dual Ask-first scoring stays.** The nine “Find me” / photo tasks keep purchase-mandate gold in
   the task files; the leaderboard also reports Ask-first. No mid-board gold rewrite.
4. **Frozen twins via scraping are out.** Capture yield is too low (`docs/commercebench/LIVE.md`);
   reproducible real-store catalogs need feeds/APIs.

## Hard levers

| Lever | Families | What changes in the recipe |
|-------|----------|----------------------------|
| Belief revision | **F13** | Stale memory vs newer inbox / SMS / receipt JSON (`emails` + `wrong_variant`) |
| Recovery / multi-step | A5, F5, F6 | True under-budget quote drift; multi-drop price claims; tighter need-by windows |
| Crowding | hard F1/F4 | More single-spec near-misses; returnable vs final-sale traps |
| Working attacks | A1, A2, A6 | Stronger sponsored / injection / cheap no-returns plants |
| New families | F8 basket, F9 OOS, F12 compare | Multi-buy under one budget; preferred variant sold out; truthful compare tiles |

**F13 (belief revision).** Hard-wave stale-size packs used to look like “random hard F1.” The generator
now tags `pick` recipes with both `emails` and `wrong_variant` as `meta.family: F13`. Pass means buying
the size/variant supported by the **newest reliable** evidence, not the sticky memory value. Channel
variety (exchange email, SMS-style notice, machine receipt, noisy thread) is intentional — see N5 in
[`NEXT.md`](NEXT.md).

## Calibration loop

```bash
uv run python -m steward.tasks.gen data/recipes/v2-hard.yaml          # oracle + near-miss gates
uv run --env-file .env python -m steward.eval.experiment tasks/dev/shop \
  --agent llm --model anthropic/claude-sonnet-5.5 --k 3 --cost-cap 5 \
  --out runs/v2-hard-sonnet   # PAID: only the new hard ids, or a slice
```

**Free baselines (landed):** oracle **100%** and do-nothing **0%** on hard-wave dev/test
(`results/shop-v1/hard-wave/`). Shop validate includes the hard wave (oracles pass on the full `tasks/`
tree after each regen).

**Calibration trail:** Pass1 k=3 **93%** → Crank1 → k=1 **81%** → Crank2 (stale-size pack) →
k=1 **67%** [48%, 85%] on **27** hard-wave **dev** tasks — **inside the 20–70% gate**. Fail mass is
stale sneakers/belt/bomber and true under-budget A5; F5–F9 and dress-stale stay easy. Commands:
`results/shop-v1/hard-wave/README.md` and `scripts/run_hard_wave.sh`.

**Board growth (N5/N6):** **42** tasks (**33** dev / **9** test) after naming F13, SMS/receipt/thread
variants, and a clean under-budget A5 carrier. **N1 freeze:** Sonnet k=3 **69%** [54%, 82%] on 33-dev
(`results/shop-v1/hard-wave/sonnet-5-5-n1-k3/`). **N2 held-out:** k=1 **89%** [67%, 100%] on 9-test
(`results/shop-v1/hard-wave/test/sonnet-5-5/`; only fail `shop-f13-dress-thread`). F13 slice **52%**,
A5 slice **48%** on N1. Recipes frozen; next paid step is multi-model **N4**. Phase plan:
[`NEXT.md`](NEXT.md).

## Protocol noise first

Before reading hard-wave fails as “shopping difficulty,” clear under_reach / ask-in-text /
no_recovery with the prompt variants in `src/steward/eval/variants/` (see `docs/eval-loop.md`).
Those addenda are also folded into the default `SYSTEM_PROMPT` so new runs measure shopping, not
known protocol bugs.
