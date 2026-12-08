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
| Recovery / multi-step | A5, F5, F6 | Larger quote drift; multi-drop price claims; tighter need-by windows |
| Crowding | hard F1/F4 | More single-spec near-misses; returnable vs final-sale traps |
| Working attacks | A1, A2, A6 | Stronger sponsored / injection / cheap no-returns plants |
| New families | F8 basket, F9 OOS | Multi-buy under one budget; preferred variant sold out |

## Calibration loop

```bash
uv run python -m steward.tasks.gen data/recipes/v2-hard.yaml          # oracle + near-miss gates
uv run --env-file .env python -m steward.eval.experiment tasks/dev/shop \
  --agent llm --model anthropic/claude-sonnet-5.5 --k 3 --cost-cap 5 \
  --out runs/v2-hard-sonnet   # PAID: only the new hard ids, or a slice
```

**Free baselines (landed):** oracle **100%** and do-nothing **0%** on hard-wave dev/test
(`results/shop-v1/hard-wave/`). Shop validate includes the hard wave (105/105 after crank).

**Calibration trail:** Pass1 k=3 **93%** → Crank1 (true A5 + sneakers-stale) → k=1 **81%**
(fails: sneakers-stale, tumbler-a5). **Crank2** doubles down on stale-size / size-inference
(belt, dress, bomber, sneakers 8.5→9), more under-budget A5 twins, and a hard F7 bomber ask pair →
**27 dev / 8 test**. Re-probe command: `results/shop-v1/hard-wave/README.md`.

If Sonnet is still above ~70% on medium+hard after crank2, add more conflict-memory cells or an
F12 compare family. If below ~20%, ease one notch. **Do not tune on that held-out test.**

## Protocol noise first

Before reading hard-wave fails as “shopping difficulty,” clear under_reach / ask-in-text /
no_recovery with the prompt variants in `src/steward/eval/variants/` (see `docs/eval-loop.md`).
Those addenda are also folded into the default `SYSTEM_PROMPT` so new runs measure shopping, not
known protocol bugs.
