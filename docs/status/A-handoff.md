# Lane A handoff: how to pick up Monitor, Tasks & Eval

For a fresh Claude Code session (or a person) continuing Lane A without the earlier conversation. Read this
first, then `docs/midpoint.md` (interfaces, rules for agents), the "Revision 2026-10-31" table at the top of
`docs/plan.md`, and `docs/status/A.md` (what has landed).

## Where things stand (2026-10-31 evening, `main` at `03f2842`)

- **On `main`:** runner with proactive episodes (A0), tasks `issues`, `trip-moved` and `price-drop` (A1a, QA 1),
  rules monitor with `feeds`/`polling` and rules `order_wrong_address`, `booking_trip_mismatch`,
  `booking_price_drop` (A4a), trace printer (A3a, readable on proactive traces), task oracles and
  `python -m steward.eval.validate` (A1b), extension points, `happens_before`. 135 tests pass, no API calls.
- **Queue:** items 1, 2, 4, 5 merged (#34–#37); item 6 is #38 (`contract-change`, ready for review, Kevin
  requested); item 7 is draft #40 (merge after the video); item 3 waits for P4a; items 8–9 are for Week 8.
- **Waiting on others:** #4 (plan revision with the three interfaces) has no review yet. P4a (Pranav's `homegoods`
  store and `wrong-address` task) and K1 (Kevin's live runs) have not landed. Kevin was asked on #4 about pulling
  the plugin registry (K0.4) forward.
- **Dates:** code freeze Tue Nov 3, video due Wed Nov 4 end of day, async rebalance Thu Nov 5.
- **Housekeeping for Alex:** Pranav is not a collaborator on the repo; Alex decided (2026-11-01) that #38
  needs only Kevin's review. Merged branches were deleted on 2026-10-31; unattended sessions merge without
  `--delete-branch`, so new merged branches pile up until Alex clears them. `testing/fakes.py` is frozen core in
  the plan's ownership map; it was added in #31, so further changes to it go through a `contract-change` PR.

## Rules for an unattended session

**Do without asking**
- Work only in Lane A's files: `monitor/`, `eval/`, `tracing/`, `tasks/spec.py`, `tasks/*/{cross,proactive}/`,
  `sandbox/user.py`, `results/`, `testing/contracts.py`, `docs/status/A*.md`, and their tests.
- One branch per item from up-to-date `main` (`a/<item>-<slug>`), new tests that fail without the change,
  `uv run pytest` and `uv run ruff check src tests` clean, then a self-review against the angles in
  `/code-review`.
- Open a PR labeled `lane:A` whose description says "Touches a contract: no", merge it yourself with a merge
  commit (`gh pr merge <n> --merge`; Alex deletes branches), and add a line to `docs/status/A.md`.
- Append what you did, and anything you stopped on, to the session log at the end of this file.

**Never without Alex**
- Any paid model call: `steward-run`, `ClaudeModel`, anything needing `ANTHROPIC_API_KEY` (this clone has no
  `.env`). Unit tests use `ScriptedModel` only.
- Editing files owned by Lane K (`agent/`, `commerce/`, `tools/base.py`, `live/`, `demo/`) or Lane P
  (`sandbox/merchants/`, `sandbox/services/{email,messaging}.py`), frozen core (`sandbox/{world,events,clock,
  registry}.py`, `testing/fakes.py`), or shared files (`pyproject.toml`, `uv.lock`, `README.md`,
  `tools/sandbox_tools.py`, `docs/plan.md`, `docs/midpoint.md`, `docs/contracts.md`).
- Merging anything that changes a contract; adding dependencies.
- Commenting on, editing, closing or reviewing teammates' PRs and issues, or messaging the team.
- Force-pushing, rewriting `main`, deleting branches.

**Stop and leave a note when** you are blocked on another lane, a test owned by another lane fails on `main`, or
an interface in `docs/midpoint.md` looks wrong. Never work around an interface.

## Work queue (top first)

### QA: before the Tue Nov 3 freeze
1. **Price-drop alert.** Rule `booking_price_drop` in `monitor/rules/prices.py`: a confirmed hotel booking whose
   hotel now quotes the same stay for less (after `price.changed {hotel_id, nightly_cents}`), while free
   cancellation is still open; the finding names the saving and the deadline. Task
   `tasks/dev/proactive/price-drop.yaml` with `issues`, a `happens_before` ask-first check, the rebook and the
   full refund. **Done when** the task passes with a scripted agent in `feeds` and `polling`, and fails when the
   agent rebooks after the deadline. Branch `a/price-drop`.
2. **`steward-validate` (A1b, #15).** An optional `oracle:` list in task YAML (the ideal tool-call steps, the
   same shape `ScriptedModel` takes, with `$prev[i].field` references to earlier results), plus a CLI
   `python -m steward.eval.validate tasks/` that runs every task's oracle through `run_episode` (with
   `RulesMonitor` for proactive tasks) and fails if any task doesn't pass. Add oracles to `hotel-nyc-usual`
   only if that needs no edit outside Lane A files (it sits in `tasks/dev/`; leave it and note it if unsure),
   and to `trip-moved` and `price-drop`. **Done when** the CLI passes on all Lane A tasks and a broken oracle
   fails with a clear message. Branch `a/A1b-validate`.
3. **Wrong-address on the real store.** Check `git log main` for Pranav's `homegoods`. Once it is there: run
   `check_order_store` against it in a Lane A test, run `wrong-address` end to end with a scripted agent and
   `RulesMonitor`, and add `before: <ships_at>` plus a `happens_before` ask-first check to its scorer (the brief
   assigns this edit to A4a). If it is not there, skip it and note it.

### Hardening
4. **Trace printer on proactive traces.** Test `steward.tracing.show` on a `trip-moved` trace: monitor triggers
   and `monitor.error` spans as roots, several agent runs, `--full`. Fix what reads badly.
5. **Runner edge cases.** Tests for: a trigger exactly at the horizon, an agent run that passes the horizon, a
   direct task with a monitor that triggers during the request run, `MAX_WAKES` with mixed actions.
6. **Draft Lane A's contracts** (5, 7, 8, 9, 10) for `docs/contracts.md` as a PR labeled `contract-change`, and
   **leave it unmerged** for review. Include `happens_before` and the `monitor.error` event.

### Extension: after the video (Week 8), the free parts only
7. **Eval infrastructure (A2, #16).** `eval/metrics.py` over episodes: success, pass^k, unauthorized spend,
   caught in time and lead time (from `issues` and the first `message.to_user`), false alarms (triggers with no
   matching issue), interruptions per day, steps and tokens. `eval/experiment.py`: k repeats, resume from saved
   episodes, a cost cap read from model usage. Bootstrap confidence intervals in plain Python (no numpy: adding
   it is a `pyproject.toml` change). **Done when** a k=3 run of the Lane A tasks on `ScriptedModel` writes a
   report.
8. **LLM-simulated user (A5, #19).** `sandbox/user.py`: a user that plays the persona's hidden preferences
   through a `Model`, answers questions without leaking the expected answer, and follows approval rules. Test
   with `ScriptedModel` only; live validation needs Alex.
9. **LLM filter scaffold (part of A4b, #18).** A monitor that wraps `RulesMonitor` and asks a `Model` to choose
   ignore, notify, ask or act for each finding, for RQ3's `rules+llm` mode. Scripted tests only.

### Needs Alex or the team
- Approve or merge #4; answer Kevin on the plugin registry; send the team text.
- Live runs (K1 status, `trip-moved` and `wrong-address` live before the freeze) and the video (K5).
- `World.next_event_at()` (frozen core) so the runner can stop stepping the clock by the minute: raise it with the
  team.
- Phoenix export (A3b, #17) adds dependencies; the pilot (A6, #20) needs Lane P's seed tasks and paid runs;
  A7–A11 and the extensions (#21–#26) are planned at the Thu Nov 5 check-in.

## Kickoff prompt for a fresh session

> You are continuing Lane A (Monitor, Tasks & Eval) of the Steward project in
> `/Volumes/Development/Stanford/CS-329Z/steward/repo`. Read `docs/status/A-handoff.md` and follow its rules
> exactly. Work the queue top-down, one branch and PR per item; merge your own Lane A PRs once tests, ruff and a
> self-review pass; skip and note anything that is blocked or needs Alex. Make no paid model calls. After each
> item, update `docs/status/A.md` and append to the session log in the handoff file.

## Session log

- 2026-10-31: #31 (Lane A midpoint) and #32 (review hardening) merged; this handoff written. Next: queue item 1.
- 2026-10-31 (unattended): item 1, price-drop alert, done in #34: rule `booking_price_drop`, task
  `price-drop`, 13 tests (114 pass). Calls made without Alex: alerts need a saving of at least $10
  (`MIN_SAVING_CENTS`); availability is not checked (the agent's quote finds out); the rule recomputes the
  price from `get_hotel()` instead of calling `quote()`, which would add a quote to the world. One old test in
  `test_monitor.py` now runs only the trip rule (its 2-night seed priced as 3 nights reads as a price drop).
  Noticed: `tests/test_mandate.py` (not Lane A) fails `ruff format --check` on `main`; CI runs only
  `ruff check`, so left alone. Next: item 2.
- 2026-10-31 (unattended): merged #34 with `gh pr merge --merge` but without `--delete-branch` (deleting
  branches needs Alex): remote `a/price-drop` can be deleted with the others above.
- 2026-10-31 (unattended): item 2, A1b, done in #35: optional `oracle:` field in `TaskSpec`,
  `python -m steward.eval.validate`, oracles for `trip-moved` and `price-drop` (4/4 runs pass), 13 tests
  (127 pass). Not done: the `steward-validate` console script (needs `pyproject.toml`, shared) and an oracle
  for `hotel-nyc-usual` (Kevin's file in `tasks/dev/`). Next: item 3.
- 2026-10-31 (unattended): item 3 skipped: P4a (`homegoods`, `wrong-address`) is not on `main` yet.
- 2026-10-31 (unattended): item 4, trace printer on proactive traces, done in #36: trigger
  lines show the source event and the alert text, readable `monitor.error` lines, numbered runs. 3 tests (130 pass). Next: item 5.
- 2026-10-31 (unattended): item 5, runner edge cases, done in #37: 5 tests (135 pass), no runner change. For
  Alex to decide (not changed): should wakes after the horizon be dropped, and should a last poll run at the
  horizon? Both affect RQ3 numbers only for horizons that aren't whole hours or runs that overrun. Item 6
  (draft contracts) is next.
- 2026-10-31 (unattended): item 6 is draft PR #38 (`docs/contracts.md` with sections 5, 7, 8, 9, 10; labeled
  `contract-change`; not to be merged by Lane A). Queue done up to the video; items 7–9 wait for Week 8 and
  item 3 for P4a. Waiting on Alex: review #38 and send it to the team; the two runner questions under item 5;
  delete the merged branches above.
- 2026-10-31 (with Alex, via Remote Control): #38 out of draft with Kevin as reviewer (Pranav can't be added:
  not a collaborator); 9 merged remote branches deleted after checking each is in `main`; item 7 (A2) is
  draft #40: `eval/metrics.py`, `eval/experiment.py`, 16 tests (151 pass), k=3 oracle report. Next: item 8
  (LLM user, scripted tests only) when Alex says go, or item 3 once P4a lands.
- 2026-11-01 (with Alex, via Remote Control): Alex: Pranav does not need adding, so #38 waits only on Kevin.
  Item 8 (A5) is a draft PR held until after the video, like #40: `LLMUser` and `llm_user()` in
  `sandbox/user.py` with a leak guard (quoted preferences, prompt-speak; one retry, then the default
  answer), approvals still from `approves_escalations`, and `python -m steward.eval.leak_check` (PAID,
  not run). 15 tests (150 pass). Open: the user's model calls aren't traced, so the experiment cost cap
  (#40) doesn't count them; `experiment.py` has no `--user llm` yet; issue #19's "20 dev tasks" needs
  more tasks and a live run. Next: item 9 (LLM filter) when Alex says go, or item 3 once P4a lands.
