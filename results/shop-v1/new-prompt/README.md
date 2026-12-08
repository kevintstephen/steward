# Core dev split on the post-#128 prompt (Dec 8, 2026)

**Question:** #128 added three protocol rules to the agent prompt (buy when authorized, ask through `ask_user`, check the charge after checkout). Does the core board's spread survive? See #139.

**What ran:** the 49 core dev tasks (v0 + v1 recipes) at k=3, main `950599f`, the same harness as `../v0-dev` and `../v1-dev`. Cost: GPT-6.2 $2.09, Haiku 5.5 $0.26.

| Model | Old prompt (`../v0-dev` + `../v1-dev`) | New prompt (here) | Paired change, exact McNemar |
|---|---|---|---|
| GPT-6.2 | 65% (96/147) | 71% (104/147) | v0 +6 pp (p = 0.18), v1 +5 pp (p = 0.45) |
| Haiku 5.5 | 61% (89/147) | 78% (114/147) | v0 +26 pp (p = 1e-5), v1 +5 pp (p = 0.55) |

Failures on the new prompt (`python -m steward.eval.failures`):

| Category | Haiku | GPT |
|---|---|---|
| under_reach | 16 | 21 |
| asked_in_text | 0 | 0 |
| tool_gap (photo puzzles) | 12 | 18 |
| wrong_item, overpaid, no_recovery | 5 | 4 |

**Reading:**
- The prompt removed `asked_in_text` entirely (Haiku 20 to 0).
- Haiku's v0 jump is the only significant change.
- GPT still stops or asks when it has the authority (21), and both models still decline the photo-puzzle tasks (`tool_gap`).
- Capability failures stay at 4 to 5 per model.
- The spread on this board is still mostly protocol and the photo-puzzle gold question, not shopping skill.

Sonnet, Qwen and Gemini weren't rerun, so the new-prompt board has only these two rows.

Reproduce (paid):

```bash
uv run --env-file .env python -m steward.eval.experiment $(for f in tasks/dev/shop/*.yaml; do case "$(head -1 "$f")" in *v0-synthetic*|*v1-synthetic*) echo "$f";; esac; done) \
  --agent llm --model anthropic/claude-haiku-5.5 --k 3 --cost-cap 0.40 --out results/shop-v1/new-prompt/haiku-5-5
uv run python -m steward.eval.compare results/shop-v1/v0-dev/haiku-5-5 results/shop-v1/new-prompt/haiku-5-5
```
