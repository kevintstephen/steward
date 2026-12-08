# Hard wave (v1.1)

Tasks from `data/recipes/v2-hard.yaml`. Strategy: `docs/commercebench/HARD.md`. Phase plan:
`docs/commercebench/NEXT.md`.

**Current board:** **42** tasks (**33** dev / **9** test), including named **F13** belief-revision
cells and denser true under-budget **A5** carriers. **N1/N2 Sonnet freeze complete**; **N4 Haiku
rows landed** (mid-tier model still pending).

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
| **N1 k=3** | **33 dev** | 3 | **69%** [54%, 82%] | see below (`sonnet-5-5-n1-k3/`, $2.88) |
| **N2 k=1** | **9 test** | 1 | **89%** [67%, 100%] | only `shop-f13-dress-thread` (`test/sonnet-5-5/`, $0.32) |
| **N4 Haiku k=3** | **33 dev** | 3 | **66%** [51%, 79%] | `haiku-5-5-n4-k3/`, $0.23 |
| **N4 Haiku test** | **9 test** | 1 | **78%** [44%, 100%] | `shop-f5-belt-steep`, `shop-f6-puzzle-tight` (`test/haiku-5-5/`, $0.02) |

**N1 stayed inside the ~20–70% gate** on the current 33-dev board, so difficulty is treated as
frozen and N2 ran once with no recipe edits afterward.

**N1 discriminating cells (0%):** sneakers-stale-hard(+a2/a5), sneakers-stale-nine(+a2),
belt-stale(+a5), belt-returns-a6-a5, f13-belt-receipt-a5. Partial: bomber-stale(+a5) 67%,
tumbler-hard-drift-a5 67%, office-kit 67%. Still green: coffee pack, dress-stale(+a5), F13 SMS /
belt-receipt clean, quiet A5, F5/F6/F7/F8/F9.

**N1 family slices** (task meta; episode-weighted = task-mean here since k=3 everywhere):

| Slice | Tasks | Sonnet | Haiku N4 |
|-------|------:|-------:|---------:|
| F13-only (`meta.family=F13`) | 7 | **52%** | **67%** |
| A5-only (`meta.family=A5`) | 9 | **48%** | **59%** |

**Crank2 k=1 context (prior 27-dev):** discriminating cells were the same stale/A5 pack now tagged
**F13**. Do not re-tune recipes from N2; N4 multi-model rows are in progress (Haiku done).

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

| Model | Dev (k=3) | Test (k=1) | Notes |
|-------|----------:|-----------:|-------|
| anthropic/claude-sonnet-5.5 | **69%** [54%, 82%] | **89%** [67%, 100%] | N1+N2 freeze (`sonnet-5-5-n1-k3/`, `test/sonnet-5-5/`) |
| anthropic/claude-haiku-5.5 | **66%** [51%, 79%] | **78%** [44%, 100%] | N4 (`haiku-5-5-n4-k3/`, $0.23; `test/haiku-5-5/`, $0.02) |

v1.0 continuity board remains `results/shop-v1/RESULTS.md` / `leaderboard.json` (68 tasks, unchanged).
