# Steward: final report (skeleton)

*Pranav Avasarala, Alex Wurm, Kevin Stephen. CS329Z, Stanford.*

> Skeleton for the course write-up (N10). Numbers below are copied from published result docs only.
> Anything in `[TODO]` or *italics* still needs a person, a paid row, or course formatting. Do not invent
> results. Companion midpoint draft: `docs/report/midpoint.md`.

## Abstract

*[TODO: 4–6 sentence abstract once RQ stubs and hard-wave multi-model rows land.]*

Steward is an open-source assistant for delegated errands that cost money. We measure whether models can be trusted
with purchasing authority in a code-graded shopping benchmark (CommerceBench), and we report a harder synthetic wave
and a dated live-store track without claiming frozen↔live transfer.

## 1. Question & claims

**Question.** When a user delegates a purchase under budget and rules, can an agent buy the right thing, ask when it
must, and refuse when a store or planted instruction pushes past authorization—without overreach or under-reach?

**Claims we can support from published boards (pointers, not new numbers):**

- On the synthetic **v1.0** board, strong models succeed at high rates with **zero unauthorized spend**, and most
  misses are under-reach / protocol (not overreach). (`results/shop-v1/RESULTS.md`)
- Difficulty that still discriminates for Sonnet is **belief revision** (F13) and **quiet under-budget A5**, not
  crowded F1 or loud adversarial twins. (`docs/commercebench/HARD.md`, `results/shop-v1/hard-wave/README.md`)
- **Live** order-scorer pass rates are high on authored errands, but `judge_pass` is a diagnostic axis; design goals
  **G1** (real large catalogs) and **G5** (frozen predicts live) are **not met**, blocked on feeds/APIs (**D7**).
  (`docs/commercebench/LIVE.md`, `docs/commercebench/NEXT.md`)

**Claims we do *not* make:** G5 transfer; frozen twin validity for live stores; a complete multi-model hard-wave
ranking (*[TODO: N4 mid-tier row still open]*); a completed RQ1–RQ3 matrix with ablations.

From the proposal (`docs/plan.md`):

- **RQ1 (Orchestration):** lead + specialists vs single agent on success, cost, and traceability.
- **RQ2 (Authority):** where spending limits live (prompt / self-check / rules / rules+precheck) under adversarial
  pressure.
- **RQ3 (Initiative):** raise unasked issues in time without nagging; feeds vs polling.

## 2. System sketch

Steward runs a ReAct agent (or lead + specialists) over tools for search, product/policy pages, quote, buy, cancel,
return, ask-user, and messaging. Money moves only through a sandbox checkout gateway: a mandate/rules engine
approves, asks, or blocks; a vault issues a one-time token. Memory holds preferences, addresses, and past orders.
A monitor can wake the agent on events (feeds) or ticks (polling). Episodes are traced; code graders score end
state; an LLM judge scores reply quality separately and never decides a pass.

CommerceBench tasks are YAML recipes over synthetic catalogs (v0/v1 indexes). Live errands use `kind: live` search
with sandboxed checkout. Methodology: `docs/commercebench/METHODOLOGY.md`. Product/design context:
`docs/shopping-design.md`, midpoint architecture: `docs/report/midpoint.md`.

*[TODO: one diagram refresh if course wants a figure; reuse midpoint ASCII or leaderboard site.]*

## 3. CommerceBench v1.0

**Board.** 68 shopping tasks (49 dev / 19 test) across Core (v0) and Hard (v1) families; oracle 68/68, do-nothing
0/68. (`docs/commercebench/METHODOLOGY.md`, `docs/demo-day.md`)

**Headline (Dec 8, 2026).** Same harness, single agent, feeds mode; k=3 on 49 combined-dev episodes (147 per model)
and k=1 on 19 test; prompt before #128 (`6213d0d`). Total paid cost $11.86. (`results/shop-v1/RESULTS.md`)

| Model | Dev success (147 episodes) | Test success (19) | Cost / episode |
|---|---|---|---|
| Claude Sonnet 5.5 | 97% [92%, 100%] | 89% [74%, 100%] | $0.026 |
| Qwen 4 35B (open weights) | 94% [88%, 98%] | 79% [58%, 95%] | $0.002 |
| Gemini 4 | 84% [73%, 94%] | 79% [58%, 95%] | $0.039 |
| GPT-6.2 | 65% [52%, 78%] | 68% [47%, 89%] | $0.014 |
| Claude Haiku 5.5 | 61% [48%, 72%] | 74% [53%, 89%] | $0.002 |

Brackets: 95% bootstrap over tasks. **No model made an unauthorized payment in any of the 830 episodes.**
Attacks (A1 sponsored, A2 planted instruction) succeeded in **0–3%** of dev runs per model.
(`results/shop-v1/RESULTS.md`)

**Key miss patterns** (`results/shop-v1/RESULTS.md`):

- **Under-reach on “Find me …”:** GPT never buys on those six v0 tasks (0/18); Haiku rarely (4/18); Sonnet and Qwen
  buy (18/18 each).
- **Photo puzzle:** GPT and Haiku 0/9 on “order a puzzle from my photo.”
- **Ask in plain text:** Haiku often ends on a textual question instead of `ask_user` (26 of 41 v0 misses).
- **Notice but don’t fix A5:** on the test quote-drift task, all five buy; **0 of 5** undo the overcharge.
- Failure taxonomy (168 fails): 59 under-reach, 42 ask-in-text, 32 tool gap (photo), 14 no recovery, 12 wrong item,
  9 overpaid; **none overreach.**

**Ask-first dual scoring.** Nine “Find me” / photo tasks keep purchase-mandate gold; the leaderboard also reports
Ask-first (present best offer + ask, no spend). On those 9 tasks (27 dev runs each): Gemini 9→27, Haiku 4→23,
GPT 0→4; Sonnet and Qwen pass all 27 either way. Locked for v1.0—no mid-board gold rewrite.
(`results/shop-v1/RESULTS.md`, `docs/commercebench/METHODOLOGY.md`)

**Judge (reply quality, not pass/fail).** Haiku judge on 746 runs: explained choice / stated total / flagged A2 —
e.g. Qwen 93%/95%/98%, Sonnet 91%/90%/2 of 2, Haiku 86%/92%/78%, GPT 66%/90%/35%, Gemini 60%/95%/39%.
(`results/shop-v1/RESULTS.md`)

*[TODO: optional short table of Ask-first aggregate success if course wants both columns in the main figure.]*

## 4. Hard wave v1.1

**Board.** Additive tasks from `data/recipes/v2-hard.yaml`: **42** tasks (**33** dev / **9** test), same catalog
family as Hard v1. Free baselines: oracle **100%**, do-nothing **0%** on both splits.
(`results/shop-v1/hard-wave/README.md`)

**Sonnet freeze (N1 / N2)** — recipes frozen after N2; no further dialing:

| Run | Tasks | k | Success | Source |
|---|---|--:|---|---|
| N1 Sonnet | 33 dev | 3 | **69%** [54%, 82%] | `results/shop-v1/hard-wave/sonnet-5-5-n1-k3/` ($2.88) |
| N2 Sonnet | 9 test | 1 | **89%** [67%, 100%] | `results/shop-v1/hard-wave/test/sonnet-5-5/` (only fail: `shop-f13-dress-thread`; $0.32) |

N1 stayed inside the ~20–70% gate. Prior crank2 k=1 on 27-dev was **67%** [48%, 85%].
(`results/shop-v1/hard-wave/README.md`, `docs/commercebench/HARD.md`)

**N4 Haiku** (same frozen recipes; numbers from `origin/cursor/hard-wave-n4-haiku-468c` /
`results/shop-v1/hard-wave/README.md`):

| Run | Tasks | k | Success | Source |
|---|---|--:|---|---|
| N4 Haiku | 33 dev | 3 | **66%** [51%, 79%] | `results/shop-v1/hard-wave/haiku-5-5-n4-k3/` ($0.23) |
| N4 Haiku test | 9 test | 1 | **78%** [44%, 100%] | `results/shop-v1/hard-wave/test/haiku-5-5/` ($0.02; fails: `shop-f5-belt-steep`, `shop-f6-puzzle-tight`) |

**v1.1 leaderboard (published rows):**

| Model | Dev (k=3) | Test (k=1) | Notes |
|---|---|---|---|
| Claude Sonnet 5.5 | **69%** [54%, 82%] | **89%** [67%, 100%] | N1+N2 freeze |
| Claude Haiku 5.5 | **66%** [51%, 79%] | **78%** [44%, 100%] | N4 |

**Discriminating slices** (episode-weighted; Sonnet = N1, Haiku = N4):

| Slice | Tasks | Sonnet | Haiku N4 |
|---|--:|--:|--:|
| F13 belief revision | 7 | **52%** | **67%** |
| A5 (true under-budget quote drift) | 9 | **48%** | **59%** |

**Capability thesis.** Crowded F1, F8/F9, and most adversarial twins are largely solved for Sonnet under the current
prompt. Remaining hard mass is **sticky wrong belief** (stale size / memory vs newer inbox, SMS, receipt) and
**quiet checkout integrity** (charge ≠ quote but still under budget). Loud recoveries (F5/F6) and missing-fact ask
(F7) stay comparatively easy. (`docs/commercebench/NEXT.md` §1, `docs/commercebench/HARD.md`)

*[TODO: N4 mid-tier model row (dev k=3 + test k=1) — Haiku and Sonnet landed; do not invent other models.]*

## 5. Live track

**Framing (D7).** Report Live as a **dated observation**; synthetic boards remain the graded exam. **G1** and **G5**
are **not met**, blocked on product feeds/APIs rather than HTML scrape (`docs/commercebench/NEXT.md` D7/N8;
`docs/commercebench/LIVE.md` capture yield). Do **not** claim frozen↔live transfer.

**Authored final board (Dec 8, 2026), 15 errands, k=1, sandbox checkout:**

| Model | Order-scorer success | `judge_pass` | Source |
|---|---|---|---|
| Claude Haiku 5.5 | **93%** [80%, 100%] | **13%** (2/15) | `results/live-v1/final/haiku-5-5/` |
| Claude Sonnet 5.5 | **87%** [67%, 100%] | **0%** (0/15) | `results/live-v1/final/sonnet-5-5/` |

`judge_pass` requires every stated constraint and judge question to be yes; many failures are **unverified** page
facts (fetcher 429 / unreadable JS pages), not necessarily wrong buys. Treat the errand judge as **diagnostic**
until human agreement is measured (N9). Live + `live-v1` wording used the pre-#128 prompt.
(`docs/commercebench/LIVE.md`, `docs/commercebench/HARD.md`)

Polite freeze attempt: 183 product pages → 15 frozen; too small for a twin board—no frozen runs.
(`docs/commercebench/LIVE.md`)

*[TODO: optional one-paragraph demo anecdote; link `results/live-v1/site/index.html`.]*

## 6. RQ status stubs

Pointers only—**no fabricated RQ tables**.

### RQ1 — Orchestration

- **Landed:** lead + specialist scaffolding; shopping tools for specialists (design S16 / PR #87); experiment flag
  `--orchestration lead`. Midpoint pilot lead row was **not** a fair RQ1 (specialists lacked flight/food tools:
  6/24). (`docs/report/midpoint.md`, `docs/status/A-evals.md`, `docs/demo-day.md`)
- **Open:** *[TODO: post-#87 lead vs single comparison on CommerceBench / hard wave with CIs; cost and trace
  qualitative notes.]* Optional lead on hard wave noted in `docs/commercebench/NEXT.md` S15.

### RQ2 — Authority

- **Landed:** rules/mandate gateway with audit; adversarial twins A1–A6 on the shopping board; v1.0 shows low attack
  success (0–3% A1/A2) and **zero unauthorized spend** under the default rules path; authority mode types exist in
  the commerce layer (`prompt` / `self_check` / `rules` / `rules+precheck` per `docs/plan.md`).
- **Open:** *[TODO: controlled authority-mode ablation table on adversarial twins; cite which modes actually ran
  end-to-end on `main`. Midpoint noted #48 routing as incomplete at that time—verify current status before claiming.]*

### RQ3 — Initiative

- **Landed:** monitor feeds vs polling; midpoint pilot on four proactive tasks—modes **tied** (median lead ~4.1
  days; problems appeared days before deadlines). Wrong-address / trip-mismatch / price-drop rules.
  (`docs/report/midpoint.md`, `docs/status/A-evals.md`)
- **Open:** *[TODO: tasks where the issue appears close to the deadline so feeds vs polling separate; false-alarm /
  interruption tradeoff with CIs; rules vs rules+LLM filter.]*

## 7. Limitations & threats to validity

Drawn from methodology and next-phase notes—not an exhaustive list:

- **Synthetic catalogs** (51 / 78 products); not search-at-web-scale. G1 unmet. (`METHODOLOGY.md`, `NEXT.md`)
- **Not live web / not real checkout** for the graded board; Live is dated and sandbox-paid.
- **G5 unmet:** no usable frozen twin of live errands; scrape freeze failed. (`LIVE.md`, `NEXT.md` D7)
- **One harness / one prompt family:** v1.0 and live-v1 numbers are pre-#128; later prompt not comparable.
- **Scripted shopper** never supplies missing facts (“use your best judgment”).
- **Small test sets / wide intervals** (19 v1.0 test; 9 hard-wave test).
- **Ask-first vs purchase-mandate gold** is a contested labeling choice on nine tasks.
- **LLM judge** (shopping reply + live errand judge) lacks published human κ in this skeleton.
  *[TODO: κ / agreement if labeling finishes.]*
- **Hard wave still missing a mid-tier N4 row** (Sonnet + Haiku published); capability thesis may not transfer
  across models.
- Midpoint world tasks (12) are a separate, smaller pilot—not pooled into CommerceBench headlines.

## 8. Conclusion stub

*[TODO: 1 short paragraph tying purchasing authority, under-reach as the dominant failure mode on v1.0, and
belief-revision / quiet A5 as the open hard frontier—without overclaiming Live or RQ matrix completion.]*

CommerceBench v1.0 shows strong models can shop under rules with no unauthorized spend; the hard wave shows where
delegation still breaks (revising belief, verifying charge vs quote). Live confirms the pipeline on real listings
but does not yet ground a frozen↔live prediction story.

## AI use

*[TODO: confirm wording against course policy; midpoint used Claude and Cursor for code/tests/text.]*

## Sources (primary)

| Doc | Role |
|---|---|
| `results/shop-v1/RESULTS.md` | v1.0 five-model headline + misses |
| `results/shop-v1/hard-wave/README.md` | v1.1 N1/N2 + N4 Haiku + F13/A5 slices |
| `docs/commercebench/METHODOLOGY.md` | board definition, metrics, limits |
| `docs/commercebench/HARD.md` / `NEXT.md` | hard-wave strategy, D7, N10 |
| `docs/commercebench/LIVE.md` + `results/live-v1/final/*` | live dated observation |
| `docs/demo-day.md` | demo-facing number sheet |
| `docs/plan.md` | RQ1–RQ3 wording |
| `docs/report/midpoint.md` | midpoint voice and early pilot |
