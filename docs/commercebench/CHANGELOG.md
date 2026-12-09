# CommerceBench changelog

## 1.1 hard wave (in progress), Dec 8, 2026
- **F12 Compare** landed additively (`data/recipes/v2-f12.yaml`, 7 tasks): sandbox `propose_options`,
  `options_compare` scorer on merchant / listed price / contrast chips (catches mislabeled color),
  Select → buy. Generate with `python -m steward.tasks.gen data/recipes/v2-f12.yaml`. Paid model rows open.
- Next-phase design: `docs/commercebench/NEXT.md` (ship N1–N4; grow F13/true A5; G1/G5 via feeds not scrape).
- Strategy locked in `docs/commercebench/HARD.md`: expand with harder synthetic tasks (not easy clones);
  Live scorers already near ceiling; frozen twins via scraping deferred (`FEEDS.md` stub for N8).
- Dual Ask-first scoring for the nine ambiguous purchase tasks remains; task gold unchanged.
- Protocol fixes from the eval-loop variants (`delegated-authority`, `verify-charge`, `ask-via-tool`) folded
  into the default ReAct `SYSTEM_PROMPT`. The v1.0 board and live-v1 ran on the earlier prompt; new runs
  aren't directly comparable with them.
- Generators: A6 (cheap no-returns) twin, F8 `basket`, F9 sold-out `pick`, denser A5/F5/F6 recipes in
  `data/recipes/v2-hard.yaml`. Free oracle **100%** / do-nothing **0%** on hard-wave splits
  (`results/shop-v1/hard-wave/`).
- **F13 belief revision** named in the generator (`emails` + `wrong_variant` → `meta.family: F13`);
  SMS / receipt / noisy-thread variants plus a clean under-budget A5 carrier. Hard wave is now **42**
  tasks (33 dev / 9 test). Paid runner helper: `scripts/run_hard_wave.sh`.
- Sonnet calibration: pass1 k=3 **93%** → crank1 k=1 **81%** → crank2 k=1 **67%** (prior 27-dev) →
  **N1** k=3 **69%** [54%, 82%] on 33-dev → **N2** held-out **89%** [67%, 100%] on 9-test.
  Discriminators: F13 belief revision (**52%** slice) and under-budget A5 (**48%**). Recipes frozen;
  multi-model N4 still open (Sonnet-only v1.1 rows until then).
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
