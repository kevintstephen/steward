#!/usr/bin/env bash
# Paid eval-loop for the three CommerceBench prompt variants (docs/eval-loop.md).
# Requires OPENROUTER_API_KEY in .env. The addenda are already in SYSTEM_PROMPT; these
# runs measure whether a *further* isolated variant still moves the needle on a baseline.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
BASE=${1:-results/shop-v1/v1-dev/haiku-5-5}
MODEL=${MODEL:-anthropic/claude-haiku-5.5}
CAP=${CAP:-1.00}

for v in ask-via-tool delegated-authority verify-charge; do
  out="runs/variant-$v"
  echo "== $v =="
  uv run --env-file .env python -m steward.eval.experiment tasks/dev/shop --agent llm \
    --model "$MODEL" --variant "$v" \
    --only-failed-in "$BASE" --controls 6 --seed 0 \
    --k 3 --cost-cap "$CAP" --out "$out"
  uv run python -m steward.eval.compare "$BASE" "$out" --out "$out/compare.md"
done
