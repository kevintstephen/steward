# Hard wave (v1.1) — free baselines

Tasks from `data/recipes/v2-hard.yaml` (A6, F8 basket, F9 OOS, denser A5/F5/F6). Strategy:
`docs/commercebench/HARD.md`.

| Check | Result |
|-------|--------|
| Oracle on 14 dev hard-wave tasks | **100%** (`free/oracle/`) |
| Do-nothing on the same | **0%** (`free/do-nothing/`) |
| Oracle on 7 held-out hard-wave test tasks | **100%** (`free/oracle-test/`) |
| Do-nothing on the same | **0%** (`free/do-nothing-test/`) |

Held-out hard test ids are under `tasks/test/shop/` with the same recipe file (belt A6, coffee OOS,
gift basket, belt price-drop, puzzle late-delivery). **Do not tune on test.**

Paid Sonnet calibration (target ~20–70% on medium+hard) still needs an API key:

```bash
uv run --env-file .env python -m steward.eval.experiment \
  $(uv run python -c "from pathlib import Path; from steward.tasks.gen.__main__ import generate; \
print(' '.join(f'tasks/dev/shop/{t[\"id\"]}.yaml' for t in generate(Path('data/recipes/v2-hard.yaml')) if t['split']=='dev'))") \
  --agent llm --model anthropic/claude-sonnet-5.5 --k 3 --cost-cap 5 \
  --out results/shop-v1/hard-wave/sonnet-5-5
```
