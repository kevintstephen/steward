# Lane A contributions (Alex): where to see them

A map from what you can open or run to the PRs behind it. Lane A is Monitor, Tasks & Eval.

## Things to open

| What | Open | PRs |
|---|---|---|
| CommerceBench results site: insights, ranked board, charts, a receipt for every run | `results/commercebench/index.html` | #113, #114, #105, #106 |
| CommerceBench Live: real errands at real stores, errands × models matrix, receipts with judge verdicts | `results/live-v1/site/index.html` | #116, #119, #123, #124, #125 |
| Benchmark card, methodology, changelog, live track | `docs/commercebench/` (README, METHODOLOGY, CHANGELOG, LIVE) | #110 |
| Leaderboard with costs and bootstrap intervals | `results/shop-v1/leaderboard.{md,html}` | #94, #105, #106 |
| Eval loop: prompt variants, failure slices, paired compare | `docs/eval-loop.md` | #112 |
| Telegram: text Steward from a phone, receipts, `/bench`, package tracking | `docs/status/A-manual-tests-telegram.md` | #93, #100, #111 |
| Demo Day run of show | `docs/demo-day.md` | #107 |

## The benchmark itself

| Piece | Where | PRs |
|---|---|---|
| 30 harder shopping tasks (F2, F5–F7, F1 dials, A3–A5 adversarial twins) | `tasks/dev/`, `tasks/test/` (`shop-*`) | #99 |
| 15 authored real-store errands, reviewed by Opus and revised | `data/errands/authored-*.yaml` | #117, #120 |
| Errands → live tasks, live store over real search and store pages, sandbox checkout | `src/steward/tasks/live.py`, `src/steward/shopping/live_store.py` | #116 |
| Errand judge (a stronger model answers each constraint from what the agent saw) | `src/steward/eval/errand_judge.py` | #116, #119 |
| Live store reads page text and the stores' own policy pages; marketplace-seller scorer | `src/steward/shopping/live_store.py` | #123, #124 |
| Real-store capture of five errands (why frozen twins wait) | `data/captures/2026-12-08-alex-live`, `docs/commercebench/LIVE.md` | #126 |
| Search providers: SerpApi, Serper, SearchAPI.io in one chain with a monthly cap | `src/steward/shopping/live/providers.py` | #98, #118 |
| Failure categories, opportunity report, pass^k, two scorings of "find me" | `src/steward/eval/` | #114 |
| Any OpenRouter model (GPT, Gemini, Qwen, Claude) | `src/steward/eval/` | #96 |
| Braintrust: experiments, chat tracing, LLM-judge scores, the errand dataset | `src/steward/eval/braintrust_sync.py`, `errands_braintrust.py` | #94, #103, #108, #116 |

## Earlier (midpoint)

Runner, proactive tasks, monitor and trace printer (#31, #32, #36, #37); task oracles and validation (#35); price-drop
rule (#34); eval metrics and resumable experiments (#40); LLM-simulated user (#42); LLM filter monitor (#43); first
live runs and the 12-task pilot (#64, #65); reproducibility and README (#67, #73, #74); midpoint report and demo
(#57–#60, #66, #68–#70).

## Cross-lane fixes merged to unblock the demo

#92 (red main: a clock in `test_my_rules`, ruff in `capture.py`), #95 (end-to-end chat tests and console smoke),
#118 (the console's live search now goes through the provider chain).
