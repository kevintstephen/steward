# Hard wave (v1.1)

Tasks from `data/recipes/v2-hard.yaml`. Strategy: `docs/commercebench/HARD.md`.

## Free baselines

| Check | Result |
|-------|--------|
| Oracle on hard-wave **dev** | **100%** (`free/oracle/`) |
| Do-nothing on the same | **0%** (`free/do-nothing/`) |
| Oracle on hard-wave **test** | **100%** (`free/oracle-test/`) |
| Do-nothing on the same | **0%** (`free/do-nothing-test/`) |

## Paid calibration

**Pass 1 (pre-crank, 14 dev tasks):** Sonnet 5.5 k=3 → **93%** [79%, 100%]. Only
`shop-f1-belt-returns-a6-a5` failed (0%). Coffee/tumbler A5s were *budget bombs* (charge >
`max_total`) so spend limits + `verify-charge` made them trivial.

**Crank (this tree):** under-budget A5 drifts (generator now rejects budget bombs), memory-only
specs, stale-email sneakers, tighter F8 budgets, later F6 announce. **16 dev / 8 test** tasks.

Re-run Sonnet on the cranked **dev** set (new `--out` so it does not resume the old 93% run):

```bash
git pull origin cursor/commercebench-hard-wave-468c

uv run --env-file .env python -m steward.eval.experiment \
  $(ls tasks/dev/shop/shop-f{1-coffee-hard-drift,1-tumbler-hard-drift,1-belt-returns-a6,1-sneakers-stale-hard,5-bomber-steep,6-dress-tight,8-office-kit,9-tumbler-oos}*.yaml) \
  --agent llm --model anthropic/claude-sonnet-5.5 --k 3 --cost-cap 5 \
  --out results/shop-v1/hard-wave/sonnet-5-5-crank1
```

Gate: ~20–70% on hard-wave **dev**. If still >70%, crank again before touching test. **Do not
tune recipes against held-out test.**
