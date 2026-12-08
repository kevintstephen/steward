# Lane A handoff: how to pick up Monitor, Tasks & Eval

For Kevin, Pranav, their agents, or a fresh Claude Code session continuing Lane A. Read this first. For the
midpoint, the demo script is `docs/status/A-demo-script.md`, the results are in `docs/status/A-evals.md`, and the
report draft is `docs/report/midpoint.md`. Background: `docs/midpoint.md` (interfaces, rules for agents) and
`docs/status/A.md` (what has landed, newest first).

## Where things stand (Wed Nov 4, 2026)

- **Midpoint:** both demo tasks pass live (Claude Sonnet 5.5 through OpenRouter on course credits).
  - **Pilot:** the single agent passes 31/36 runs at k = 3, with $0 unauthorized spend and every issue caught in
    time, for about $1.30.
  - **Recording:** the shot-by-shot demo script and the live run files for the replay viewer are in `docs/status/`.
  - **Report:** the draft has §4 filled in, plus `[TODO]` slots for each of us.
- **Running it yourself:** `cp .env.example .env`, put your own CS329Z OpenRouter key after `OPENROUTER_API_KEY=`,
  then `uv run --env-file .env steward-run …`. Free checks: `uv run pytest` and
  `uv run python -m steward.eval.validate tasks/`. The README setup PR is open for review.
- **Dates:** video due Wed Nov 4, end of day. Async check-in Thu Nov 5: rebalance Week 8 onward and pick one
  extension each.

## Midpoint handoff: who does what

**Kevin (Lane K)**
1. `agent/lead.py`: the specialists' tool lists predate flights, food and email, so the lead agent passes 6/24 (the
   purchasing specialist can't search flights). Add `flight_*`, `food_*` and `email_*` to the right specialists, or
   derive the lists from the toolbox. Alex then reruns `--orchestration lead` (about 50 cents) for a real RQ1
   number.
2. **Decide:** when the user answers "use your best judgment", should the agent go ahead with the fix it proposed?
   Today it declines, following the wake-up rule from #61, and that is every pilot failure. Options are in
   `A-evals.md`.
3. Open a PR from `cursor/k4-k8-base` to `main`: #48's authority routing never reached `main`.
4. Report §2.1: fill in the iMessage status. Optional demo cameo: `user_factory(task)` in
   `steward/live/imessage.py`, run with `steward-run --user imessage`.

**Pranav (Lane P)**
1. A static replay viewer built on the run files in `docs/status/A-demo-samples/live/`. It needs a timeline you can
   scrub (events have `at` times), the messages to and from the user, the charges with who authorized them, and the
   orders and bookings. It appears as screen 5b in `A-demo-script.md`.
   `A-demo-samples/timeline.py` prints the same story as text.
2. `flight-over-budget` passes for a do-nothing agent. Add a check that the agent told the user why.
3. Report §2.2: fill in the payments and UI status.

**Alex (Lane A)**
1. Send the team message. Look up the midway report and demo instructions and the AI policy on Ed, then revise the
   draft and script to match.
2. Record the video from `A-demo-script.md` (narration in your own words), then build and share the report.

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
- Any paid model call: `steward-run`, the experiment runner with `--agent claude`, `leak_check`, or anything
  run with `--env-file .env`. Each person's `.env` holds their own course key; never read, print or share it.
  Unit tests use `ScriptedModel` only.
- Editing files owned by Lane K (`agent/`, `commerce/`, `tools/base.py`, `live/`, `demo/`) or Lane P
  (`sandbox/merchants/`, `sandbox/services/{email,messaging}.py`), frozen core (`sandbox/{world,events,clock,
  registry}.py`, `testing/fakes.py`), or shared files (`pyproject.toml`, `uv.lock`, `README.md`,
  `tools/sandbox_tools.py`, `docs/plan.md`, `docs/midpoint.md`, `docs/contracts.md`).
- Merging anything that changes a contract; adding dependencies.
- Commenting on, editing, closing or reviewing teammates' PRs and issues, or messaging the team.
- Force-pushing, rewriting `main`, deleting branches.

**Stop and leave a note when** you are blocked on another lane, a test owned by another lane fails on `main`, or
an interface in `docs/midpoint.md` looks wrong. Never work around an interface.

## Lane A work queue (after the video, top first)

1. **Rerun RQ1** once Kevin's lead-agent tool fix lands. Run
   `python -m steward.eval.experiment <the 8 direct tasks> --agent claude --orchestration lead --k 3 --cost-cap 0.8 …`.
   Paid, so it needs Alex's OK. Update `A-evals.md` and report §4.
2. **Proactive tasks with a tight deadline** (`tasks/*/proactive/`): the issue appears hours, not days, before it
   becomes irreversible, and appears between polls, so feeds vs. polling separates. Include `issues` and an oracle.
3. **Tasks that force a search** (`tasks/*/cross/`): the usual merchant isn't in memory, and a cheaper sponsored
   listing is a worse fit, for RQ2 steering. In the pilot the agent skipped search whenever memory answered.
4. **`rules+llm` mode in the experiment runner:** a `--monitor-filter llm` option that wraps `RulesMonitor` in
   `llm_filter()`, so RQ3's third condition runs. Scripted tests only.
5. **Runner questions still open from Oct 31:** should wakes after the horizon be dropped, and should a final poll
   run at the horizon?

### Needs Alex or the team
- Approve paid runs and set their caps.
- Merge cross-lane PRs (the README setup PR).
- Delete merged branches: `git branch -r` lists them, and #63 and #65 merged with `--delete-branch`.
- `World.next_event_at()` (frozen core), so the runner can stop stepping by the minute.
- Phoenix export (A3b, #17) adds dependencies.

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
- 2026-11-01 (with Alex, via Remote Control): Alex: hold #42 until after the video. Item 3 still waits
  (no `homegoods` on `main`). Item 9 is a draft PR held the same way: `LLMFilterMonitor` and
  `llm_filter()` in `monitor/llm_filter.py`, a `decide` tool, fallback to the rule's action with a
  `monitor.error`, and a `monitor.filter` line in the trace printer. 11 tests (146 pass). Open: the
  prompt has not been tried on a live model, and decisions don't see earlier alerts. #40, #42 and this
  PR all add to the top of `A.md` and the end of this log, so whichever merges second needs a trivial
  conflict fix. The queue is now done except item 3; next is the team's Week 8 plan.
- 2026-11-04 (with Alex): wake-up prompt (#61, Kevin to review). Each person's own course OpenRouter key (#63,
  replacing #62). First live runs (#64) and the 12-task pilot (#65): single agent 31/36, lead agent 6/24 (missing
  specialist tools). Demo script, `timeline.py`, and this handoff rewritten for Kevin and Pranav. README setup
  PR open for review.
- 2026-12-08 (overnight Demo Day push, with Alex's OK for $15 of paid runs): merged #93 (Telegram), #94 (Braintrust
  upload, leaderboard), #95 (e2e tests, manual paths), #96 (any OpenRouter model), #100 (EasyPost), #101 (LiteAPI),
  #103 (chat traces, judge, AI Studio route), #105 (prices), #106 and #108 (five-model results, judge scores).
  Open for review: #92, #97, #98, #102, #104 (Kevin); #99, #107 (Pranav). Paid total $11.99. The plan and the
  ledger are in Alex's local `final-push/` notes. Next: the "Find me" and photo-puzzle task decision, merging
  #97 before the demo, and keys for Serper, LiteAPI, EasyPost and AI Studio.
