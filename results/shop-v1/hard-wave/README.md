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

| Run | Tasks | k | Success | What failed |
|-----|------:|--:|--------:|-------------|
| Pass 1 | 14 dev | 3 | **93%** | only belt A5 (coffee/tumbler A5 were budget bombs) |
| Crank1 k=1 | 16 dev | 1 | **81%** | sneakers-stale-hard(+a2), tumbler-a5 |
| **Crank2** | **27 dev / 8 test** | — | pending | more stale-size + true A5s + F7 bomber ask |

Crank2 adds: belt/dress/bomber stale-size, sneakers 8.5→9, A5 twins on those, F7 bomber size ask/known.

### Re-probe (Sonnet k=1 on crank2 **dev**, fresh `--out`)

```bash
git pull origin cursor/commercebench-hard-wave-468c

uv run --env-file .env python -m steward.eval.experiment \
  $(uv run python -c "from pathlib import Path; from steward.tasks.gen.__main__ import generate; \
print(' '.join(f'tasks/dev/shop/{t[\"id\"]}.yaml' for t in generate(Path('data/recipes/v2-hard.yaml')) if t['split']=='dev'))") \
  --agent llm --model anthropic/claude-sonnet-5.5 --k 1 --cost-cap 3 \
  --out results/shop-v1/hard-wave/sonnet-5-5-crank2-k1
```

Gate: ~20–70% on hard-wave **dev**. If still ≳75%, crank again. **Do not tune recipes against held-out test.**
