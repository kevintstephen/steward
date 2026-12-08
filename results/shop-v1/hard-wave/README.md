# Hard wave (v1.1)

Tasks from `data/recipes/v2-hard.yaml`. Strategy: `docs/commercebench/HARD.md`. Phase plan:
`docs/commercebench/NEXT.md`.

**Current board:** **42** tasks (**33** dev / **9** test), including named **F13** belief-revision
cells and denser true under-budget **A5** carriers. Paid freeze still pending (N1/N2).

## Free baselines

Refreshed on the **42**-task board (33 dev / 9 test):

| Check | Result |
|-------|--------|
| Oracle on hard-wave **dev** | **100%** (`free/oracle/`) |
| Do-nothing on the same | **0%** (`free/do-nothing/`) |
| Oracle on hard-wave **test** | **100%** (`free/oracle-test/`) |
| Do-nothing on the same | **0%** (`free/do-nothing-test/`) |

Re-run free baselines after regenerating recipes if the id list changes:

```bash
uv run python -m steward.tasks.gen data/recipes/v2-hard.yaml
uv run python -m steward.eval.validate tasks/
```

## Paid calibration

| Run | Tasks | k | Success | What failed |
|-----|------:|--:|--------:|-------------|
| Pass 1 | 14 dev | 3 | **93%** | only belt A5 (coffee/tumbler A5 were budget bombs) |
| Crank1 k=1 | 16 dev | 1 | **81%** | sneakers-stale-hard(+a2), tumbler-a5 |
| **Crank2 k=1** | **27 dev** | 1 | **67%** [48%, 85%] | stale sneakers/belt/bomber + belt A5 (see below) |
| N1 k=3 (current 33-dev) | 33 dev | 3 | *pending — needs API key* | — |

**Crank2 k=1 was inside the ~20–70% gate** on the prior 27-dev set. Discriminating cells (all 0%):
sneakers-stale-hard(+a2/a5), sneakers-stale-nine(+a2), belt-stale(+a5), bomber-stale,
belt-returns-a6-a5. Still green: dress-stale, F5/F6/F7/F8/F9, most F1/A1/A2. Those stale packs are
now tagged **F13**. **Do not crank recipes on k=1 alone; run N1 on the current board.**

### N1 / N2 commands

```bash
# Helper (same as below)
scripts/run_hard_wave.sh n1
scripts/run_hard_wave.sh n2   # only after N1 stays in band; no recipe edits after

uv run --env-file .env python -m steward.eval.experiment \
  $(uv run python -c "from pathlib import Path; from steward.tasks.gen.__main__ import generate; \
print(' '.join(f'tasks/dev/shop/{t[\"id\"]}.yaml' for t in generate(Path('data/recipes/v2-hard.yaml')) if t['split']=='dev'))") \
  --agent llm --model anthropic/claude-sonnet-5.5 --k 3 --cost-cap 5 \
  --out results/shop-v1/hard-wave/sonnet-5-5-n1-k3
```

If k=3 stays in ~20–70%, treat difficulty as frozen. Then **once** on held-out test (k=1, no recipe edits):

```bash
uv run --env-file .env python -m steward.eval.experiment \
  $(uv run python -c "from pathlib import Path; from steward.tasks.gen.__main__ import generate; \
print(' '.join(f'tasks/test/shop/{t[\"id\"]}.yaml' for t in generate(Path('data/recipes/v2-hard.yaml')) if t['split']=='test'))") \
  --agent llm --model anthropic/claude-sonnet-5.5 --k 1 --cost-cap 2 \
  --out results/shop-v1/hard-wave/test/sonnet-5-5
```

## Leaderboard placeholder (v1.1)

Publish Sonnet (then multi-model) rows here after N1/N2. Until then the **v1.0** continuity board
remains `results/shop-v1/RESULTS.md` / `leaderboard.json` (68 tasks, unchanged).
