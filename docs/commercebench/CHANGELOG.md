# CommerceBench changelog

## 1.1 hard wave (in progress), Dec 8, 2026
- Strategy locked in `docs/commercebench/HARD.md`: expand with harder synthetic tasks (not easy clones);
  Live scorers already near ceiling; frozen twins via scraping deferred.
- Dual Ask-first scoring for the nine ambiguous purchase tasks remains; task gold unchanged.
- Protocol fixes from the eval-loop variants (`delegated-authority`, `verify-charge`, `ask-via-tool`) folded
  into the default ReAct `SYSTEM_PROMPT`.
- Generators: A6 (cheap no-returns) twin, F8 `basket`, F9 sold-out `pick`, denser A5/F5/F6 recipes in
  `data/recipes/v2-hard.yaml`. Free oracle **100%** / do-nothing **0%** on hard-wave splits
  (`results/shop-v1/hard-wave/`).
- Sonnet k=3 pass 1 on the first 14-task wave: **93%** (only under-budget A5 failed). Crank 1: refuse
  budget-bomb A5 drifts in the generator, memory-only specs, stale-email sneakers, tighter baskets →
  16 dev / 8 test. Re-calibrate Sonnet before freezing hard-wave model rows.
- Live: judge questions on authored-01/03/10 rewritten toward reply-visible evidence so `judge_pass` can score
  without unreadable pages; frozen twins still deferred (see `LIVE.md`).

## 1.0, Dec 8, 2026
- Named CommerceBench. Core is the 38 v0 tasks (S12); Hard is the 30 v1 tasks (PR #99): F2, F5, F6, F7, harder F1 settings,
  and the A3 to A5 twins.
- First five-model results: Sonnet 5.5, Haiku 5.5, GPT-6.2 Sol, Gemini 4 Hydrogen, Qwen 4 35B (830 episodes).
- Two scorings for the nine purchase-only tasks ("Find me" and the photo puzzles): Delegated and Ask-first. Task files
  unchanged.
- Failure categories, pass^k, overreach and under-reach rates added to the leaderboard.

## 0.1, Dec 7, 2026
- 38 Core tasks on the v0 synthetic catalog; Sonnet 5.5 calibration at 84/84 on Core dev, which showed Core alone
  was too easy for frontier models.
