# CommerceBench changelog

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
