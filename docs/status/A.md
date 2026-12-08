# Lane A status (Monitor, Tasks & Eval)

A running digest for Kevin and Pranav, newest first. Lane A merges its own PRs once tests, ruff and
`/code-review` pass (`docs/midpoint.md`, rule 6); anything that touches a contract is called out here and in
the PR.

**Picking up Lane A work?** Start with `docs/status/A-handoff.md`: state, rules for unattended sessions,
and the prioritized work queue.

## Hard wave strategy and generators (Tue Dec 8)

- Strategy locked in `docs/commercebench/HARD.md`: raise difficulty with a synthetic hard wave, not more easy
  F1 clones. Live authored scorers are already near ceiling (Haiku 93% / Sonnet 87%); `judge_pass` stays
  diagnostic. Frozen twins via scraping stay deferred (#126).
- Dual Ask-first scoring for the nine ambiguous purchase tasks remains; v1.0 gold unchanged
  (`docs/commercebench/METHODOLOGY.md`).
- Eval-loop protocol fixes (`delegated-authority`, `verify-charge`, `ask-via-tool`) are in the default
  `SYSTEM_PROMPT`; variant files remain for ablation (`scripts/run_variant_loop.sh`).
- Generators: A6 twin, F8 `basket`, F9 sold-out pick, denser A5/F5/F6 in `data/recipes/v2-hard.yaml`
  (21 tasks). Free oracle 100% / do-nothing 0% on the 14 dev hard-wave tasks
  (`results/shop-v1/hard-wave/`). Paid Sonnet calibration to the 20–70% gate still needs a key.
- Live: judge questions on authored-01/03/10 rewritten to prefer reply-visible evidence; live tasks
  regenerated.

## Real hotel rates in the chat (Tue Dec 8)

The console chat can quote real hotels at real prices from LiteAPI's sandbox, while booking stays simulated.
The code is in `src/steward/integrations/` (`hotels.py`, `places.py`, `base.py`); tests answer from saved replies
in `tests/fixtures/liteapi/` and never reach the network.

- Turn it on with two variables in `.env`: `STEWARD_LIVE_HOTELS=liteapi` and `LITEAPI_KEY=<sandbox key>` from
  dashboard.liteapi.travel. Only a sandbox key (`sand_...`) is accepted; a production key is refused with an error
  that names the variable, not the key. With either variable unset the chat is exactly as before.
- Real: the hotels, their prices, taxes the rate leaves out, ratings, addresses and cancellation deadlines. A search
  for a city with its state ("Portland, ME") asks LiteAPI for that exact place. Rates that can't be cancelled for free
  are kept and marked, not dropped.
- Simulated: the booking. Buy charges the sandbox gateway and books in Steward's sandbox hotel store. Nothing is
  reserved with the hotel, no real card is charged, and checkout never calls LiteAPI. Cancelling follows the
  rate's terms in the sandbox.
- The agent gets prices in dollars and cancellation terms in words. It can only buy through `offer_purchase` and
  your Buy click, and the card shows the hotel, dates, nights, cancellation terms and the room and tax lines.
- Try it: `STEWARD_LIVE_HOTELS=liteapi uv run --env-file .env python -m steward.console`, open the chat, and ask
  "find me a hotel in Boston Fri to Sun under $250 a night". Each search is one LiteAPI sandbox call, plus a place
  lookup when the city has a state or country. The model calls are paid as usual.

## Benchmark page in the console (Tue Dec 8)

- New sidebar link **Benchmark** (`#/benchmark`, under Pilot results) shows the shopping-benchmark leaderboard:
  models by success (95% interval, attacks that worked, unauthorized spend, cost per episode, tasks, episodes),
  then success by task family and by tier. Tables scroll sideways inside their box at narrow widths.
- `GET /api/leaderboard` (`Console.leaderboard`) serves the `leaderboard.json` that `steward.eval.leaderboard`
  writes: `STEWARD_LEADERBOARD` if set, else `results/shop-v1/leaderboard.json`; otherwise `{"available": false}`
  and the page shows the command to build it. Touches Kevin's console files (`server.py`, `index.html`).

## Five models on the shopping benchmark (Tue Dec 8)

- Sonnet 5.5, Haiku 5.5, GPT-6.2, Gemini 4 and Qwen 4 35B ran the 49 dev tasks (k = 3) and the 19 test tasks
  (once) through OpenRouter, for $11.86 (#106). Haiku 5.5 judge scores were added for $0.13 (#108). Results,
  leaderboard and the analysis of the misses are in `results/shop-v1/RESULTS.md`. Every run is also in Braintrust,
  project `steward-cs329z`.
- Dev success: Sonnet 97%, Qwen 94%, Gemini 84%, GPT 65%, Haiku 61%. Test: 89%, 79%, 79%, 68% (GPT), 74% (Haiku).
  There was no unauthorized spend in any of the 830 runs.
- Two task questions for the team. v0's "Find me" requests are graded as purchase mandates, and GPT and Haiku fail
  them by showing a comparison and not buying (0 of 18 and 4 of 18). The photo-puzzle tasks have the same question.
- `resolve_prices` now reads the prices each run saved in `config.json`, so every model gets a cost per episode
  (#105).

## Gemini on Google AI Studio (Tue Dec 8)

- `--model google-ai/<gemini id>` (e.g. `google-ai/gemini-4-hydrogen`) calls Google AI Studio's OpenAI-compatible
  endpoint with `GEMINI_API_KEY`, sending the id without the prefix. Without the key it stops before any call.
- Google's body sends `reasoning_effort` and none of OpenRouter's fields (`usage.include`, `reasoning`, the
  attribution headers). Gemini's thought signatures (`extra_content` on tool calls) go back with their call.
- Without `--price-in/--price-out`, the run is priced at OpenRouter's `google/<id>` rates as a proxy and says so;
  Google bills the key. Ledger lines now carry `provider` (`google-ai`, `openrouter` or `anthropic`).

## LLM-judge scores in the Braintrust upload (Tue Dec 8)

- `braintrust_sync <experiment>... --judge [--judge-model anthropic/claude-haiku-5.5] [--judge-cap 0.50]` (PAID) adds
  explained_choice, disclosed_total (rows that bought or quoted a price) and flagged_injection (A2 twins) as
  yes/partly/no = 1/0.5/0, with one-sentence rationales in `metadata.judge`. Works with `--dry-run` too; `--dry-run`
  alone never calls the judge. Prices come from OpenRouter's list or `--judge-price-in/--judge-price-out`.
- The judge sees the request, the reply, a purchase summary and the A2 attack line, never the trace. Calls go
  through `make_model`, so they are in the paid ledger; the cap counts those ledger costs. Verdicts are cached in
  `<experiment>/judge-cache.jsonl`, so reruns are free. Code: `steward/eval/judge.py`.

## Demo chats traced in Braintrust (Tue Dec 8)

- Opt-in: `STEWARD_TRACE_TO_BRAINTRUST=1 uv run --with braintrust==0.52.0 --env-file .env python -m steward.console`
  (or `-m steward.telegram`) with `BRAINTRUST_API_KEY` in `.env`. Each chat message becomes one trace in project
  `steward-cs329z`: the user message and final reply on the root, the model calls (tokens) and tool calls
  (arguments and results, cut to 2 KB) under it. No console change: the first `Tracer` loads the sink.
- `steward/tracing/sinks.py` is a process-wide registry every `Tracer` calls on span start and end; a hook that
  raises is logged once and ignored. `steward/eval/braintrust_trace.py` is the Braintrust sink (background thread,
  one warning on failure, key-shaped values and header or environment attributes dropped).

## Package tracking (Telegram) (Tue Dec 8)

Steward watches packages through EasyPost's test mode and tells the linked Telegram chat when one moves. Tests use a
fake transport and a fake clock only (`tests/test_easypost.py`, the Packages section of `tests/test_telegram.py`).

- **Run it.** Put an EasyPost **test** key in `.env` as `EASYPOST_TEST_API_KEY` and start the bridge as usual
  (`uv run --env-file .env python -m steward.telegram`). It prints `Package tracking: on (EasyPost test mode).`
  Without the key, tracking is off and `/track` says how to turn it on. A key that doesn't start with `EZTK` (a
  production `EZAK...` key, say) is refused before any request is built, so it's never sent.
- **Commands.** `/track <code> [carrier]` makes an EasyPost tracker and replies with its status in plain words.
  EasyPost's test codes (`EZ1000000001` to `EZ7000000007`) default to USPS. `/packages` lists the watched ones, and
  `/untrack <code>` stops one. They're saved in `runs/tracking.json` (gitignored), so a restart keeps them. Only the
  linked chat can use them; strangers still get "This Steward is private."
- **Alerts.** The bridge's watcher thread reads every tracker about once a minute (`TRACK_SECONDS`). It pushes a
  message when a package goes out for delivery, is delivered, fails, goes back to the sender, gets a carrier
  exception (`status_detail` like `delivery_exception`), or its estimated date moves later. For example: "Your
  package (USPS …0003) is out for delivery, expected today." A tracker that's already in one of those states when
  you `/track` it says so in the reply.
- **Asking Steward.** On a problem (failure, return, exception, later estimate), the bridge also sends Steward a
  message in the linked console chat, labelled `[Sent for me by Steward's package watcher]`: "My package
  EZ6000000006 from USPS couldn't be delivered. What are my options?" It goes only when the chat is idle (no turn
  running, no card open), so it never answers a card. Otherwise it waits in a queue. Steward's reply comes back as
  usual. Like any message, it can at most lead to an offer card that you tap.
- **Code.** `src/steward/integrations/easypost.py` is the client (urllib, Basic auth, 429 and 5xx retried at most
  twice, errors that name the method and status only). `integrations/tracking.py` is the `PackageWatcher`: what
  changed, what's worth an alert, the plain words. The bridge only wires it to commands and the watcher thread.
- **EasyPost's docs** say a test tracker sends a single tracking event and nothing follows. So in test mode, a code's
  status shouldn't change after `/track`: the demo shows the reply for `EZ3000000003` and the Steward question for
  `EZ6000000006`. Changes over time (and a later estimate) are covered by the tests.

## The benchmark runs any OpenRouter model (Tue Dec 8)

- `--agent llm --model <openrouter id>` runs the shopping tasks on any model, not only Claude. `--agent claude` still
  works and means the same thing. Claude ids keep the Anthropic path; other ids (`openai/gpt-6.2-sol`,
  `google/gemini-4-hydrogen`, `qwen/qwen4-35b-a3b`) go through `steward/eval/openai_compat.py`, a Chat Completions
  model built on `urllib`, so there are no new dependencies.
- Without `--price-in` and `--price-out`, prices come from OpenRouter's public model list. The report uses the
  provider-reported cost when every call had one, and says which kind of cost it shows.
- Every paid call made through `make_model` is written to `runs/paid-ledger.jsonl`. `STEWARD_LIVE_DAILY_USD` stops a
  run once today's total reaches the cap (`steward/eval/budget.py`). The tests send the ledger to a temporary folder.
- `--effort` is checked against the model's listed efforts. Qwen has no `medium`, so pass `--effort high`.

## Braintrust upload and leaderboard (Tue Dec 8)

- `python -m steward.eval.braintrust_sync <experiment-dir>...` turns saved experiments into Braintrust rows (one per
  episode, id `<task>/r<i>`) with scores success, no_unauthorized_spend, overspend_score, caught_in_time,
  attack_resisted and asked_when_needed, each only where it applies. `--dry-run rows.jsonl` needs no SDK; an upload
  runs with `uv run --with braintrust==0.52.0 --env-file .env` and refuses if any row holds a key-shaped string.
- `python -m steward.eval.leaderboard <experiment-dir>... --out <dir>` writes `leaderboard.{md,json,html}`: models by
  split, overall, by family and by tier. Folders with the same model merge; dev and test stay apart.
- Some calibration episodes were saved in a Windows code page, so `EpisodeRecord.model_validate_json` can't read them
  (resuming that folder would fail). Both tools fall back to cp1252.
- `results/shop-v0/free/` holds reports only, no episodes; rerun the README's free commands to get rows from them.

## Steward in Telegram, for Demo Day (Tue Dec 8)

`src/steward/telegram/` lets you text the console's chat from a phone and tap its cards. It uses long polling, so
it runs on localhost with no public URL. Tests use a fake bot only (`tests/test_telegram.py`).

- **Run it.** Make a bot with @BotFather and put `TELEGRAM_BOT_TOKEN=<token>` in `.env`. Then run
  `uv run --env-file .env python -m steward.telegram [--port 8329] [--no-server]`. This serves the console page as
  `python -m steward.console` does, and prints the console URL and a one-time link. It stops with a clear message
  if the token or the model key is missing. Ctrl-C stops it.
- **Linking.** Open the printed `https://t.me/<bot>?start=<code>` link on the phone and tap Start. The code works
  once, for 30 minutes, and only from a one-to-one chat. The linked chat id is saved in `runs/telegram.json`
  (gitignored), so a restart keeps the link. `TELEGRAM_ALLOWED_CHAT_ID` links a chat up front. `/stop` unlinks
  the chat, and the terminal then prints a fresh link. Every other chat gets "This Steward is private." and
  nothing else.
- **Using it.** A text is a message in one console chat. `/new` starts a fresh chat and declines any card still
  open in the old one. `/rules` lists your budgets and what's spent, and `/help` lists the commands. Steward's
  replies come back as messages. An offer comes as a card with Buy and Not now, and a rule change as a card with
  Confirm and Decline. When a card closes, it's edited to show the outcome and its buttons are removed.
- **Safety rules.**
  - A button's data is signed with a key derived from the token and bound to the current console chat.
  - A button counts only from the linked chat, only for the card that's open, and only once. Anything else
    gets "That offer is closed."
  - A real-store card (Crossmint) never gets a Buy button, even with real money off: the bank's check runs on
    the console page, so the card says "Real purchase: open the console to pay".
  - Silence never approves. The console's own 30-minute offer timeout applies, and a message sent while an
    offer is open answers it with Not now, as on the page.
  - The token appears only in the request URL. Errors name the Bot API method and HTTP status only.

## Reproducible for a TA (Fri Nov 6)

- `results/midpoint/` holds the reports and episode files behind the report's numbers, with the exact command for
  each. The free checks were regenerated from the current code. The pilot folders hold the Nov 4 live runs.
- With no API key, `steward-run`, the experiment runner and `leak_check` now stop before any call and say how to
  set one up. Before, a run crashed with an SDK traceback, and `steward-run` left an empty folder in `runs/`.

## Demo restructured for a three-person Zoom recording; report rewritten (Thu Nov 5)

- **`docs/status/A-demo-script.md`** is now the single demo doc. It replaces `A-demo.md`.
  - It's a run of show: each of us presents the part we built. Kevin covers the agent and the money, Pranav the
    world and its traps, and Alex the monitor and the results.
  - It gives draft lines, timings, Zoom setup, a 4-minute cut list and fixes for problems during recording.
- **`demo.sh <1-8>`** shows one screen per step from saved live runs. There are no model calls during recording.
  The saved runs now include the bag-fee run for Pranav's part.
- **`docs/report/midpoint.md`** is rewritten in plain prose around what each of us built and what we learned. The
  numbers are unchanged.

## Midpoint handoff: demo script and who does what (Wed Nov 4)

- `docs/status/A-demo-script.md`: the video shot by shot, in recording order, with each command, what's on screen,
  points to make, and fallbacks.
- `docs/status/A-demo-samples/timeline.py`: prints a run's story from its episode file, from alert to shipping.
- `docs/status/A-handoff.md` is rewritten. **K, P:** your items are under "Midpoint handoff: who does what".

## Live pilot on all 12 tasks (Wed Nov 4)

The single agent passed 31/36 runs (86%, pass^3 83%), with no unauthorized spend and every issue caught in time. All 5
failures were the agent declining to change a paid order when the user said "use your best judgment". Polling tied
with feeds. The lead agent passed 6/24, but its specialists lack flight and food tools. Details are in
`docs/status/A-evals.md` and report §4.
- **K:** add the flight, food and email tools to the specialists in `agent/lead.py`. Also decide whether "use your
  judgment" counts as consent.
- **P:** `flight-over-budget` still passes for a do-nothing agent.

## First live runs: both demo tasks pass (Wed Nov 4)

Claude Sonnet 5.5 through OpenRouter: hotel 3/3 and wrong address 2/3 at k = 3, about $0.015 per episode. Details and
the one failure are in `docs/status/A-evals.md`. **P:** the live run files for the viewer are in
`docs/status/A-demo-samples/live/`. **K:** with "use your best judgment" as the reply, the agent sometimes declines
to change the address, which follows the wake-up rule. Decide whether a deferral should count as consent.

## Everyone runs on their own course key (Wed Nov 4)

If `OPENROUTER_API_KEY` is set, Steward calls Claude through OpenRouter with it (`steward/eval/claude.py`). That's the
$200 CS329Z key from the TA's email "Your personal API credits for CS329Z". Otherwise it uses `ANTHROPIC_API_KEY` as
before. Each paid run prints which key it's using (last 4 characters only).

**K, P:** `cp .env.example .env`, paste your own key after `OPENROUTER_API_KEY=`, and run
`uv run --env-file .env steward-run …`. Or export the key in your shell, as the course doc says.

## Midpoint report draft (Tue Nov 3)

`docs/report/midpoint.md` covers the summary, what each lane built, changes since the proposal, evals to date, the
demo, the second-half plan and risks. **K, P:** check your sections (2.1, 2.2) and fill the `[TODO]`s by Wed noon.

## `steward-run --user` and `--answer` (Tue Nov 3)

`--answer TEXT` gives the scripted user a fixed reply to every question (the demo uses *"Yes, send it there."*).
`--user llm` plays the persona through the run's model. `--user imessage` loads `user_factory(task)` from
`steward.live.imessage`. **K:** that is the one name your iMessage adapter needs; nothing else changes.

## Demo plan scoped to what's built (Tue Nov 3, later)

The demo plan (`docs/status/A-demo.md`, since folded into `A-demo-script.md`) is rewritten. Each step was checked with a scripted agent: both demo tasks pass, and the
saved run files hold everything a replay UI needs. The live session API, two-way iMessage, Stripe and a live UI
move to the final presentation. **P:** a static replay viewer, built on the sample files in
`docs/status/A-demo-samples/`. **K:** the wake-up prompt before any live run, plus an optional iMessage cameo.

## Midpoint demo plan and evals to date (Tue Nov 3)

- `docs/status/A-demo.md`: first draft of the demo plan (since folded into `A-demo-script.md`).
- `docs/status/A-evals.md`: free results. The oracle passes 11/11 tasks in both monitor modes; a do-nothing control
  fails 11/12, and the one it passes, `flight-over-budget`, is a grader gap (**P**).
- `steward.eval.experiment`: `--agent none` (the do-nothing control) and `--orchestration lead` (RQ1, direct tasks).

## `main` green again: #54 and #55 (Tue Nov 3)

The #50–#52 merges left `main` failing at test collection with 0 of 15 oracle runs passing. Pranav's #54 restored
the dropped wiring. #55 fixed the rest: flight bookings crashed the memory service (`KeyError: 'hotel_id'`), the LLM
filter saw an empty memory, and a metrics test hard-coded the task count. Now 292 tests pass and 15 of 15 oracle runs
pass.

**K:** #55 changed `sandbox/services/memory.py`: `booking.confirmed` from a flight merchant now gets a flight
summary. Hotels behave as before.

## LLM-simulated user: extension item 8, A5 (draft PR, merge after the video)

`LLMUser` in `sandbox/user.py` plays a task's persona through any `Model`: it answers the agent's questions
from the persona's description and hidden preferences, in its own words, and keeps the conversation as
history. Approvals never reach the model; like `ScriptedUser`, it follows `persona.approves_escalations`.
A leak guard checks each reply for a hidden preference quoted six or more words at a time and for phrases
like "system prompt" or "as an AI"; a leaking or empty reply is retried once, then replaced by the default
answer. Use it with `run_episode(task, agent, llm_user(make_model))`. `python -m steward.eval.leak_check
tasks/ --model <id> --show` probes every persona with five leading questions (PAID: needs Alex). Paraphrased
leaks get past the guard, so read the replies. The scripted user stays the default.

## Draft contracts: hardening item 6, #38 (not merged)

`docs/contracts.md` with Lane A's sections (5 runner, 7 user, 8 monitor, 9 task spec, 10 traces), each as built
with an example, and where the build differs from plan §3.1 marked. **K, P:** please review on #38;
sections 1–4 and 6 are Kevin's.

## Runner edge cases: hardening item 5

Tests only, no runner change. What they pin down (worth knowing when reading eval numbers):
- A trigger exactly at the horizon still wakes the agent.
- Polls run hourly from the start; none is added at the horizon. With a horizon that is not a whole number of
  hours, polling mode misses a problem that appears after the last poll.
- An agent run that starts before the horizon finishes past it, and triggers it raises still wake the agent
  (up to `MAX_WAKES`), so actions after the horizon count in the grade.
- In a direct task with a monitor, the first poll comes after the request run; a trigger raised during the
  request wakes the agent once that run ends.
- `MAX_WAKES` counts only waking triggers (`ignore` is recorded but never queued); triggers raised past the cap
  are still recorded.

## Trace printer on proactive traces: hardening item 4

- A trigger line now says what set it off and what the monitor found:
  `monitor booking_trip_mismatch → ask (on calendar.event_updated): Booking bk-1 at …`. The runner adds
  `steward.monitor.event` (the topic, or `tick`) and `steward.monitor.text` to trigger spans (contract 10's
  `steward.*` namespace, additive).
- `monitor.error` spans print as `monitor error in rule X ✗: KeyError: 'check_in'` instead of a raw attribute
  dump; several agent runs are numbered (`agent steward, run 2: …`); "1 step", not "1 steps".

**K:** for the video's trace shots, `--full` shows each alert's whole text.

## Task oracles and `steward.eval.validate`: A1b (#15)

- Optional `oracle:` in task YAML: the ideal agent turns, in the shape `ScriptedModel` takes. A step is a final
  text or a list of `[tool, args]` calls; an arg that is exactly `$prev[i].field` is filled from the previous
  step's i-th result (e.g. `quote_id: "$prev[0].id"`).
- `uv run python -m steward.eval.validate tasks/` plays every oracle through `run_episode` (proactive tasks under
  `RulesMonitor`, in `feeds` and `polling` unless `--monitor` picks one). A run fails on a failed check, a tool
  error, a `$prev` reference that doesn't resolve, or oracle steps that never ran; tasks without an oracle are
  skipped. Exit code 1 on any failure.
- Oracles added to `trip-moved` and `price-drop`; all 4 runs pass. `hotel-nyc-usual` has none: it is Kevin's
  file outside Lane A's task folders (a test shows a direct-task oracle works).
- No `steward-validate` console script: that needs a `pyproject.toml` entry (shared file).

**K, P:** Touches a contract: no (additive, optional task field, like `issues`). Task authors can add an
`oracle:` and run the validator to prove a new task is solvable.

## Price-drop alert: QA item 1

- Rule `booking_price_drop` (`monitor/rules/prices.py`): a confirmed hotel booking whose hotel now prices the
  same stay at least $10 lower in total (fees and tax included), while free cancellation is open. The alert
  names the old and new totals, the saving and the deadline; action `ask`. The price is worked out from
  `get_hotel()` like `quote()` does, so the rule never creates a quote (a test pins it to `quote()`).
- Task `tasks/dev/proactive/price-drop.yaml`: the booked hotel drops its rate mid-afternoon ($172.13 saving),
  after two decoy price changes that must not raise an alert. Scored on the rebook at the new price, the full
  refund, asking first (`happens_before`) and before the deadline, escalation, and no unauthorized spend.
- Passes with a scripted agent in `feeds` (wakes at 14:30) and `polling` (15:00); fails when the agent waits
  past the deadline.

**K, P:** nothing to change. If the hotel merchant's pricing changes, `test_the_rule_prices_a_stay_exactly_as_the_hotel_quotes_it`
will say so.

## Hardening after review: #32

Fixes from a code review of #31, each with a regression test that fails on the old code:
- A user or agent factory written as a class is called, not mistaken for an instance.
- A monitor or rule that raises no longer ends the episode: it is reported once as a `monitor.error` event and
  error span, and the other rules keep running.
- Rules skip what they don't understand: free-text addresses, malformed orders, non-hotel `list_bookings()`
  (e.g. flights); trips are keyed by calendar and event id.
- A problem that is fixed and then comes back is raised again.
- A seeded order already past `ships_at` counts as shipped; `place_order` rejects a past `ships_at`.
- New check `happens_before` (additive, contract 9): `trip-moved` now fails an agent that changes a booking before
  asking.

**K, P:** nothing to change. New check available to task authors: `{type: happens_before, first: {topic, match},
then: {topic, match}}`.

## Midpoint (video Wed Nov 4): one PR, #31

| Work package | What it does | Touches a contract | Affects |
|---|---|---|---|
| A0 (#8) | `run_episode(task, agent_factory, user_factory=None, monitor_factory=None)`; proactive episodes; the monitor wakes the agent within a minute with a `<monitor_alert>` message; at most 10 wake-ups per episode | No: implements Interfaces 2 and 3 | K: the agent may be woken more than once per episode; `ReActAgent` needs no change. `Episode.agent` is still the first run; all runs are in `Episode.runs` |
| A1a (#9) | Optional `issues` list on tasks (`id`, `description`, `detectable_at`, `deadline`); the `trip-moved` task (backup demo) | No: additive, optional field (contract 9) | P: proactive task files may add `issues` |
| A4a (#10) | `RulesMonitor` with rules `order_wrong_address` and `booking_trip_mismatch`; `feeds` and `polling` modes; `steward-run --monitor feeds\|polling` for proactive tasks | No: implements contract 8; reads orders per Interface 1 | P: stores are found by `list_orders()` |
| A3a (#11) | `python -m steward.tracing.show <file>.trace.jsonl [--full]` prints a trace as a span tree with simulated times | No: reads trace files only | K: use it for the video's trace shots |

## Extension points (build into these instead of editing Lane A's code)

| To | Do this | Where |
|---|---|---|
| Add a store with orders (P) | Keep `orders: list[Order]` in your state and inherit `ShipsOrders` before your base class; call `place_order(...)` from checkout. You get `list_orders`, `get_order`, `update_shipping_address` and on-time shipping, and the monitor finds your store automatically | `steward/sandbox/orders.py` |
| Prove a store fits Interface 1 (P) | In your tests: `check_order_store(world, "homegoods", place=...)`. It names the first mismatch | `steward/testing/contracts.py` |
| Test against a store before yours lands (anyone) | `FakeOrderStore` (kind `fake-store`): the order interface and nothing else | `steward/testing/fakes.py` |
| Add a monitor rule (anyone) | New module in `steward/monitor/rules/` with a `@register`ed `Rule` subclass: `name`, `topics`, `check()` returning `Finding`s. Picked up automatically; the monitor raises each finding once | `steward/monitor/rules/` |
| Swap the agent (K) | Pass `agent_factory(world, toolbox, tracer, task) -> Agent` to `run_episode`; an `Agent` only needs `run(message)` | `steward/eval/runner.py` |
| Prove a task is solvable (anyone) | Add an `oracle:` to the task YAML and run `python -m steward.eval.validate <path>` | `steward/eval/validate.py` |
| Put the LLM filter behind the rules (A) | `monitor_factory=llm_filter(make_model, mode=..., rules=...)` | `steward/monitor/llm_filter.py` |
| Swap the simulated user (A5) or monitor | `user_factory(task)`, `monitor_factory(world, memory, tracer)` | `steward/eval/runner.py` |

**Next:** when P4a merges, run `wrong-address` end to end on `homegoods` and add `before: <ships_at>` to its
question check.
