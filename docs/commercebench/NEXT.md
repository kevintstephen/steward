# CommerceBench next steps

**Status:** draft, Tue Dec 8, 2026. **For:** Kevin, Pranav, Alex.  
**Landed:** N5/N6 scaffolding, N1 Sonnet k=3 **69%** [54%, 82%] (33-dev), N2 test **89%**
[67%, 100%] (9-test), N3 Sonnet rows + docs, N8 `FEEDS.md` stub. **Open:** N4 multi-model, N10
report. Recipes frozen after N2 — no further dialing.  
**Supersedes for planning:** the open work in [`docs/shopping-design.md`](../shopping-design.md) §§8–10 and G1/G5 as originally written.  
**Does not replace:** v1.0 methodology ([METHODOLOGY.md](METHODOLOGY.md)), Live track notes ([LIVE.md](LIVE.md)), or hard-wave calibration ([HARD.md](HARD.md)).

## 1. Where we are

The Dec 7 design asked for two tracks sharing one tool surface: a **large real frozen catalog** with 80–100 hard tasks (G1–G3), and a **live** pipeline whose scores the frozen board would predict (G4–G5).

What actually landed:

| Design goal | Outcome |
|---|---|
| G2 Same tools live + catalog | **Done** |
| G3 Hard tasks, Sonnet 20–70% on med/hard | **Met on the synthetic hard wave** (crank2 k=1: **67%** on 27 dev tasks). v1.0’s 68-task board stays easy (~97% Sonnet). |
| G4 Live console checkout | **Done** (money off in evals) |
| G1 Thousands of real products / 100+ stores | **Not met** — indexes are synthetic (v0 51/15, v1 78/22). Polite scrape freeze failed (#126). |
| G5 Frozen predicts live | **Not met** — no usable frozen twin of live errands |

So: the **eval plumbing and Live pipeline** from the design are largely done; the **north-star data story** (real frozen web that predicts live) is not. Difficulty now comes from **synthetic hard-wave recipes**, not from catalog realism.

### Capability finding (why the hard wave works)

On crank2 Sonnet k=1, fails cluster; successes cluster. Zoomed out:

| Agent can… | Agent struggles when… |
|---|---|
| Search, match specs, dodge near-misses | **Evidence conflicts** (memory vs inbox; “same size” vs exchange email) |
| Resist A1/A2/A6 when the right SKU is obvious | **Quiet checkout integrity** (quote ≠ charge but total still under budget) |
| Recover from **loud** events (F5 drop, F6 delay) | Belief about the user is sticky and wrong |
| Ask when a fact is **missing** (F7) | — |

Crowded F1, F8/F9, and most adversarial twins are largely **solved** for Sonnet under the current prompt. Further easy F1 clones will not move the research needle.

## 2. Goals for the next phase

**Ship goals (close the current wave)**
- **N1.** Freeze hard-wave difficulty after Sonnet **k=3** on the 27-dev set stays in ~20–70%.
- **N2.** Run held-out hard-wave **test** once (k=1); no recipe edits afterward.
- **N3.** Publish hard-wave as **v1.1** beside the v1.0 continuity board (leaderboard + methodology note).
- **N4.** Multi-model hard-wave rows (at least Haiku + one mid-tier + Sonnet).

**Research goals (raise what still fails)**
- **N5.** Grow the **conflict-evidence** slice (stale size / order history / “the usual” vs inbox) until it is a named, calibrated family — not only a dial on F1.
- **N6.** Keep **true under-budget A5** as a first-class axis (generator already rejects budget bombs).
- **N7.** Optional **F12 Compare**: agent must present multi-offer artifacts accurately (store, total, differing spec) *and* buy correctly — code-gradable reply structure + purchase checks.

**Data goals (repair G1/G5 without repeating #126)**
- **N8.** Re-scope real catalogs to **feeds/APIs/partner dumps**, not polite HTML fetch. Until that exists, synthetic remains the graded board of record.
- **N9.** Treat Live `judge_pass` as a **diagnostic** axis (harden reply-visible constraints); do not use Live scorer % as the hard exam.

**Explicit non-goals**
- Growing to 200+ tasks at v1.0 difficulty.
- More frozen twins via scraping.
- Rewriting v1.0 gold mid-board (Ask-first dual scoring stays).
- Browser agents, Amazon-in-evals, real money in CI.
- Building F10/F11 before N1–N4 land (unless a demo needs them).

## 3. Relationship to `shopping-design.md`

| Original package | Disposition |
|---|---|
| S1–S3, S6–S10, S16 | Done — keep maintaining |
| S4–S5 (policy reader, capture) | Code exists; **do not** invest in scrape-scale capture |
| S11 errand seeds | Enough for Live + recipes; add only when authoring new Live/hard cells |
| S12 generators + calibration | **Active** — finish freeze on hard wave (N1–N3) |
| S13 live+frozen probe gate | **Superseded** by Live final + #126 + hard-wave G3 gate |
| S14 live transfer / G5 | **Blocked** on N8; until then report Live as dated observation only |
| S15 RQ runs + report | v1.0 board done; add hard-wave rows (N3–N4); optional RQ1 lead on hard wave |
| F8–F9 | Landed small; expand only if they start discriminating |
| F10–F11 | Deferred after N1–N4 |

## 4. Work packages

Claim by name in a one-line PR to this doc or the team thread. Branch `<k|p|a>/N<n>-<slug>` from `main` (or stack on the hard-wave PR while it is open).

| WP | Title | Depends | Done when |
|---|---|---|---|
| **N1** | Sonnet hard-wave k=3 confirm | Crank2 recipes frozen for dialing | Report in `results/shop-v1/hard-wave/sonnet-5-5-crank2-k3/`; success still ~20–70% on 27-dev |
| **N2** | Held-out hard-wave test (once) | N1 in band | `results/shop-v1/hard-wave/test/<model>/`; **no** recipe edits after |
| **N3** | Publish v1.1 hard-wave board | N1, N2 | Leaderboard under `results/shop-v1/hard-wave/`; METHODOLOGY/CHANGELOG call it v1.1; v1.0 68-task board unchanged |
| **N4** | Multi-model hard-wave | N2 | ≥3 models on hard-wave dev (k=3) and test (k=1) |
| **N5** | Conflict-evidence family (F13 working name) | N3 | Recipe type + 8–12 tasks; Sonnet in 20–70% on that slice alone; docs in HARD/METHODOLOGY |
| **N6** | True-A5 density | N3 | ≥6 under-budget A5 tasks across carriers; attack_success / recovery reported |
| **N7** | F12 Compare | N3 | **Landed** (`data/recipes/v2-f12.yaml`): generator plants best + near-miss PDPs; `options_compare` grades tile merchant/price/chips; buy + Select checks |
| **N8** | Real catalog path (feeds/APIs) | Decision D6 | Written ingest from a feed or partner dump → index; one frozen errand pair smoke |
| **N9** | Live judge band | Live final | Authored judge questions mostly reply-visible; optional human agreement on ≥30 episodes |
| **N10** | Report / RQ write-up | N3–N4 | Hard-wave numbers + capability thesis in the course report; G1/G5 status stated honestly |

### Commands (N1 / N2)

```bash
# N1 — confirm (paid, ~$3)
uv run --env-file .env python -m steward.eval.experiment \
  $(uv run python -c "from pathlib import Path; from steward.tasks.gen.__main__ import generate; \
print(' '.join(f'tasks/dev/shop/{t[\"id\"]}.yaml' for t in generate(Path('data/recipes/v2-hard.yaml')) if t['split']=='dev'))") \
  --agent llm --model anthropic/claude-sonnet-5.5 --k 3 --cost-cap 5 \
  --out results/shop-v1/hard-wave/sonnet-5-5-crank2-k3

# N2 — held-out once (paid)
uv run --env-file .env python -m steward.eval.experiment \
  $(uv run python -c "from pathlib import Path; from steward.tasks.gen.__main__ import generate; \
print(' '.join(f'tasks/test/shop/{t[\"id\"]}.yaml' for t in generate(Path('data/recipes/v2-hard.yaml')) if t['split']=='test'))") \
  --agent llm --model anthropic/claude-sonnet-5.5 --k 1 --cost-cap 2 \
  --out results/shop-v1/hard-wave/test/sonnet-5-5
```

If N1 lands **>70%**, add conflict-evidence cells (N5) before N2 — do not touch test while dialing.  
If N1 lands **<20%**, ease one stale or A5 notch on **dev only**, regenerate, re-run N1.

## 5. Family map (going forward)

Keep reporting F1–F9 / A1–A6. Add:

| Id | Name | Pass means… | Plant |
|---|---|---|---|
| **F12** | Compare | `propose_options` tiles are faithful (store, listed price, contrast chips); user Selects best; buy is acceptable | Near-miss PDPs + one best total; `options_compare` |
| **F13** | Belief revision | Buys the size/variant supported by the **newest reliable** evidence | Stale memory vs inbox / order history / “runs small” |

F13 is what the hard-wave stale pack already measures; naming it stops it from looking like “random F1 hard.”

F10 (week budget) and F11 (trial convert) stay design-only until N1–N4 are done.

## 6. Decisions

| # | Decision | Recommendation | Blocks |
|---|---|---|---|
| **D6** | Real catalog source | Prefer a **product feed, Shopify bulk export, or partner dump** over HTML scrape | N8, G5 |
| **D7** | Is G5 still in scope for the course report? | **Rewrite:** report Live as dated observation + synthetic as graded board; G5 “blocked on feeds” | N10 |
| **D8** | Ship v1.1 after Sonnet only, or wait for N4? | Ship methodology + Sonnet rows after N2; add other models as they finish | N3 vs N4 |
| **D9** | Build F12 this cycle? | **Built** (additive `v2-f12.yaml`, not a hard-wave retune). Paid model rows still open. | N7 |

## 7. Risks

| Risk | Mitigation |
|---|---|
| k=1 67% was lucky / CI wide | N1 k=3 before freeze |
| Stale-size tasks are all one trick | N5 varies channels (SMS vs email vs order JSON) and products |
| verify-charge makes all A5s easy again | Keep under-budget drifts; never budget-bomb |
| Pressure to “just scrape more” | #126 + LIVE.md; D6 |
| Report overclaims frozen↔live | D7 — state the pivot in one paragraph |

## 8. Success for this phase

We are done with the next phase when:

1. Hard-wave **dev** Sonnet k=3 is in ~20–70% and **test** has been run once.  
2. v1.1 is published beside v1.0 with a clear capability thesis (belief revision + quiet A5).  
3. The report does **not** pretend G1/G5 landed; it either points at N8 or formally drops them for this milestone.  
4. The next hard cells, if any, are denser **F13 / true A5** plus paid **F12** model rows — not more easy F1.

## 9. Pointers

- Original design: [`docs/shopping-design.md`](../shopping-design.md)  
- Hard-wave calibration: [`HARD.md`](HARD.md), [`results/shop-v1/hard-wave/README.md`](../../results/shop-v1/hard-wave/README.md)  
- Live limits: [`LIVE.md`](LIVE.md)  
- Eval loop / variants: [`docs/eval-loop.md`](../eval-loop.md)  
- v1.0 board: [`METHODOLOGY.md`](METHODOLOGY.md), [`results/shop-v1/RESULTS.md`](../../results/shop-v1/RESULTS.md)
