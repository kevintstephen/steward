# The eval loop: testing a fix against CommerceBench

How to test a change to the agent's behavior against the benchmark before anyone edits the agent. A fix starts
as a **prompt variant** in `src/steward/eval/variants/`, is run on the tasks that failed plus a few that passed,
and is compared episode by episode with the saved baseline. Only a variant that holds up on dev, and then once on
test, goes to the agent's owner as a proposed change to the default prompt in `src/steward/agent/react.py`.

Every command runs from the repo root. Commands marked PAID call a model: ask before running them, and keep a
`--cost-cap`. Everything else is free.

## The loop

1. **Measure.** Start from a saved baseline run on dev, e.g. `results/shop-v1/v1-dev/haiku-5-5`, or make one:

   ```
   uv run --env-file .env python -m steward.eval.experiment tasks/dev/shop --agent llm \
       --model anthropic/claude-haiku-5.5 --k 3 --cost-cap 2 --out runs/base-haiku     # PAID
   ```

2. **Classify the failures.** Read `report.md`, the failing checks of each failed episode, and its trace
   (`uv run python -m steward.tracing.show runs/base-haiku/<task>/r0.trace.jsonl`). Once `steward.eval.failures`
   lands, its categories also show in step 6.

3. **Pick one failure** that recurs across tasks and models, not one task's quirk.

4. **Write a variant** with a hypothesis: copy one of the three drafts and edit it.

   ```yaml
   name: verify-charge
   description: Check the charged total against the quote after buying, and fix an overcharge.
   hypothesis: >-
     H2: the agent keeps an order that charged more than its quote; asking it to compare and act
     should raise the pass rate on overcharge tasks at the cost of a few extra steps elsewhere.
   system_addendum: >-
     After checkout, compare what you were charged ...
   # optional: effort: high, max_steps: 40
   ```

   The addendum is appended to the default system prompt after a blank line. Keep it to at most three plain,
   general sentences: no task, product, store or check names, or it will only teach the benchmark. Check the
   plumbing for free (the do-nothing agent runs with the variant's prompt and step limit):

   ```
   uv run python -m steward.eval.experiment tasks/dev/shop --agent none --variant verify-charge \
       --k 1 --out runs/dry-verify-charge
   ```

5. **Run the slice with controls** (dev only). `--only-failed-in` keeps the tasks with at least one failed
   episode in the baseline (repeatable for several baselines); `--controls N --seed S` adds N tasks that passed
   every episode there, so damage elsewhere shows up. The chosen ids are printed and saved in `slice.json`.

   ```
   uv run --env-file .env python -m steward.eval.experiment tasks/dev/shop --agent llm \
       --model anthropic/claude-haiku-5.5 --variant verify-charge \
       --only-failed-in results/shop-v1/v1-dev/haiku-5-5 --controls 6 --seed 0 \
       --k 3 --cost-cap 1 --out runs/dev-haiku-verify-charge                             # PAID
   ```

   Use the same model, effort and k as the baseline. `--tasks-from ids.txt` (one id per line) runs a hand-picked
   list instead. `config.json` records the variant's name and the sha256 of its file, so a rerun with the same
   `--out` resumes, and one with an edited variant is refused: give an edited variant a new `--out`.

6. **Compare**, paired by (task, repeat) on the episodes both folders ran:

   ```
   uv run python -m steward.eval.compare results/shop-v1/v1-dev/haiku-5-5 \
       runs/dev-haiku-verify-charge --out runs/dev-haiku-verify-charge/compare.md
   ```

   It writes `compare.md` and `compare.json`: each side's pass rate, per-task flips (improved, regressed, same),
   an exact McNemar test on the paired episodes, a 95% bootstrap interval of the difference (resampling tasks),
   cost and step deltas, the regressed tasks with their failing checks, and failure categories when
   `steward.eval.failures` exists. "Configs differ in" should list only `variant`. Accept a variant when the
   failed slice improves clearly (McNemar p below 0.05, or an interval that excludes zero) and no control task
   regresses; otherwise revise it on dev, or drop it.

7. **Confirm once on test.** Run the accepted variant on the full test split, once, and compare with the test
   baseline. Test is never used to tune: no edits after this run. A variant that fails here is dropped, not
   revised against test.

   ```
   uv run --env-file .env python -m steward.eval.experiment tasks/test/shop --agent llm \
       --model anthropic/claude-haiku-5.5 --variant verify-charge --k 3 --cost-cap 1 \
       --out runs/test-haiku-verify-charge                                               # PAID
   uv run python -m steward.eval.compare results/shop-v1/test/haiku-5-5 \
       runs/test-haiku-verify-charge --out runs/test-haiku-verify-charge/compare.md
   ```

8. **Propose the default change** to the agent's owner with both `compare.md` files: the addendum, the hypothesis,
   and the dev and test numbers. They decide whether and how it goes into `SYSTEM_PROMPT`; the variant files
   never change the agent on their own.

## Notes

- A variant applies to the single ReAct agent, on every task it runs. `--orchestration lead` with `--variant` is
  refused, and so is `--agent oracle`, which has no prompt.
- A variant's `effort` is the default for the run; passing a different `--effort` is refused. Without a variant,
  the config and the agent are exactly as before.
- The leaderboard and the Braintrust sync show the variant in the agent's name (`claude-haiku-5.5 (variant
  verify-charge)`), so a variant run never merges with its baseline. A slice run is a row over fewer tasks; use
  the compare report, not the leaderboard, to judge it.
- The three drafts target the failures seen in the shop-v1 runs: `delegated-authority` (H1, stops at a
  recommendation), `verify-charge` (H2, keeps an overcharged order) and `ask-via-tool` (H3, ends the turn with a
  question instead of asking). Those three addenda are also folded into the default `SYSTEM_PROMPT` so new
  hard-wave runs measure shopping difficulty, not known protocol bugs. Keep the variant files for ablation:
  `scripts/run_variant_loop.sh` re-runs them against a baseline when you have an API key.
