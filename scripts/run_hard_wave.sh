#!/usr/bin/env bash
# Paid hard-wave calibration / freeze commands (docs/commercebench/NEXT.md N1–N2, N4).
# Requires OPENROUTER_API_KEY in .env. Free oracle/do-nothing baselines already live under
# results/shop-v1/hard-wave/free/.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

MODE=${1:-n1}
MODEL=${MODEL:-anthropic/claude-sonnet-5.5}
K_DEV=${K_DEV:-3}
K_TEST=${K_TEST:-1}
CAP_DEV=${CAP_DEV:-5}
CAP_TEST=${CAP_TEST:-2}

dev_tasks() {
  uv run python -c "from pathlib import Path; from steward.tasks.gen.__main__ import generate; \
print(' '.join(f'tasks/dev/shop/{t[\"id\"]}.yaml' for t in generate(Path('data/recipes/v2-hard.yaml')) if t['split']=='dev'))"
}

test_tasks() {
  uv run python -c "from pathlib import Path; from steward.tasks.gen.__main__ import generate; \
print(' '.join(f'tasks/test/shop/{t[\"id\"]}.yaml' for t in generate(Path('data/recipes/v2-hard.yaml')) if t['split']=='test'))"
}

case "$MODE" in
  n1|dev)
    out=${OUT:-results/shop-v1/hard-wave/sonnet-5-5-n1-k${K_DEV}}
    echo "== N1 hard-wave dev ($MODEL k=$K_DEV) -> $out =="
    # shellcheck disable=SC2046
    uv run --env-file .env python -m steward.eval.experiment $(dev_tasks) \
      --agent llm --model "$MODEL" --k "$K_DEV" --cost-cap "$CAP_DEV" --out "$out"
    ;;
  n2|test)
    out=${OUT:-results/shop-v1/hard-wave/test/sonnet-5-5}
    echo "== N2 hard-wave held-out test ($MODEL k=$K_TEST) -> $out =="
    echo "Run only after N1 stays in ~20–70%; do not edit recipes afterward."
    # shellcheck disable=SC2046
    uv run --env-file .env python -m steward.eval.experiment $(test_tasks) \
      --agent llm --model "$MODEL" --k "$K_TEST" --cost-cap "$CAP_TEST" --out "$out"
    ;;
  list-dev)
    dev_tasks
    ;;
  list-test)
    test_tasks
    ;;
  *)
    echo "Usage: $0 {n1|n2|list-dev|list-test}" >&2
    echo "Env: MODEL K_DEV K_TEST CAP_DEV CAP_TEST OUT" >&2
    exit 2
    ;;
esac
