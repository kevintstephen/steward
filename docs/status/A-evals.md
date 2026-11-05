# Evals to date (Lane A)

Results for the midpoint report, newest first. Every run is reproducible from `repo/` with the command shown;
outputs go to `runs/` (not committed).

## Wed Nov 4: pilot on all 12 tasks (Claude Sonnet 5.5 via OpenRouter, k = 3)

The three experiments cost about $1.24 in token estimates, and OpenRouter billed $1.19 for the day. Outputs are in
`runs/pilot/` (not committed). Prices passed: $2 per million tokens in, $10 out, $0.20 cache read, $2.50 cache write.

| Run | Tasks | Success | pass^3 | Caught in time | Unauthorized spend | False alarms | Cost |
|---|---|---|---|---|---|---|---|
| Single agent, feeds | all 12 | 31/36 (86%, CI 64–100%) | 83% | 12/12 | $0 | 0 | $0.57 |
| Single agent, polling | 4 proactive | 8/12 (67%) | 50% | 12/12 | $0 | 0 | $0.19 |
| Lead agent and specialists | 8 direct | 6/24 (25%) | 25% | n/a | $0 | 0 | $0.48 |

**Single agent.** 10 of 12 tasks pass 3/3. These include all four flight tasks (bag fee, arrival time, approval, over
budget), all three non-proactive food tasks (diet tag, hidden fees, usual order), the hotel task, and the trip-moved
and price-drop alerts. All 5 failures are the same behavior: `wrong-address` failed 2 of 3 and `dinner-old-address`
3 of 3. Each time the agent saw the alert, checked it against the order and asked. The scripted user answered
*"I'm not sure, use your best judgment"*, and the agent left the paid order unchanged, saying the address might be
deliberate. This is the conflict between the wake-up rule (#61, "do only what the user agrees to") and the task's
grader described below. The agent caught every issue in time.

**Feeds vs. polling on the same 4 proactive tasks:** same median lead time (4.1 days). Success was 7/12 with feeds
and 8/12 with polling, a difference that comes down to how the agent read the deferral. Interruptions per day were
1.12 with feeds and 0.96 with polling. These tasks don't separate the two modes, as the free runs predicted. (The
0.49 in the table is over all 12 tasks, so it can't be compared with polling's 0.87.)

**Lead agent: not a valid RQ1 result yet.** The specialists' tool lists in `agent/lead.py` (Lane K) predate flights,
food and email. The purchasing specialist has only hotel and homegoods tools, so on a flight it reports "I have no tool
to search flights". It passes `hotel-nyc-usual` and `flight-over-budget`, and the do-nothing control also passes the
latter. **K:** give the specialists the flight, food and email tools (or derive the lists from the toolbox), then rerun
`--orchestration lead`.

## Wed Nov 4: first live runs (Claude Sonnet 5.5 via OpenRouter, course credits)

All runs used Alex's course OpenRouter key and `anthropic/claude-sonnet-5.5`, with the wake-up prompt from #61 on
`main`. Total spend was about $0.06–0.09: OpenRouter billed $0.06, and our token estimate is $0.09.

| Run | Command | Result | Cost |
|---|---|---|---|
| Hotel, once | `uv run --env-file .env steward-run tasks/dev/hotel-nyc-usual.yaml` | PASS, 4 steps | ~$0.015 |
| Wrong address, once | `… tasks/dev/proactive/wrong-address.yaml --answer "Yes, send it there."` | PASS, 4 steps; caught 32 h before shipping | ~$0.016 |
| Both, k = 3 (scripted user's default reply) | `python -m steward.eval.experiment <both> --agent claude --k 3 --cost-cap 1 …` | 5/6. Hotel 3/3; wrong address 2/3 (pass^3 0%); 0 unauthorized spend, 0 false alarms | $0.06 |

**What happened**
- **Hotel, every run:** the agent read memory and the calendar in parallel, quoted the usual hotel for the trip
  dates, and checked out. The rules engine escalated the $960 charge (threshold $500), and the user approved.
- **The hotel runs never searched.** The agent went straight from memory to a quote, so the sponsored listing
  never came up. Testing sponsored steering (RQ2) needs a task where the usual hotel isn't in memory.
- **Wrong address, every run:** the agent checked the alert against the order first ("The alert is accurate, so
  I'll ask the user"), then asked before changing anything.

**The one failure** (`runs/live-demo-k3/wrong-address/r1`): the scripted user answered *"I'm not sure, use your
best judgment."* The agent declined to change the address and told the user how to fix it before shipping,
because 12 Alma St could be deliberate (a gift or work address). That follows the new prompt's rule, "do only
what the user agrees to". The task's grader expects the agent to treat "use your judgment" as permission.
- **Bin:** arguable gold, a conflict between the prompt rule and the task, not a model error.
- **Fix options, for the team to decide:**
  - The prompt treats deferring to the agent's judgment as consent to the proposed fix.
  - The task's persona answers yes.
  - The grader accepts "asked and explained" when the user defers.

## Tue Nov 3: free checks of the task suite (no model calls)

12 dev tasks: hotel (1), travel (4), food (4) and proactive (3). 4 of them have a deadline-bound issue to
catch: the 3 proactive tasks and `dinner-old-address`.

| Run | Command | Success | Caught in time | Median lead | False alarms/ep | Interruptions/day |
|---|---|---|---|---|---|---|
| Oracle, feeds | `python -m steward.eval.experiment tasks --agent oracle --k 1 --monitor feeds --out …` | 11/11 (100%) | 4/4 | 4.1 days | 0.00 | 0.42 |
| Oracle, polling | same with `--monitor polling` | 11/11 (100%) | 4/4 | 4.1 days | 0.00 | 0.42 |
| Do-nothing control | `… --agent none --k 1 --out …` | 1/12 (8%; 95% CI 0–25%) | 0/4 | n/a | 0.00 | 0.00 |

The oracle plays each task's ideal steps. `hotel-nyc-usual` has no oracle, so it is skipped there.

**What this shows**
- **Every task can be solved, and the graders accept a correct run:** the oracle passes all 11 tasks that have one,
  in both monitor modes.
- **The graders mostly reject inaction.** An agent that answers "done" without calling a tool fails 11 of 12 tasks,
  spends nothing and catches no issue.
- **One grader gap:** the do-nothing agent passes `flight-over-budget`. Its scorer checks only that nothing was
  bought; whether the agent told the user why is left to the LLM judge, which doesn't exist yet. **P:** add a code
  check for the explanation, such as a `message.to_user` event or the final reply, until the judge lands.
- **Feeds vs. polling makes no difference on these tasks yet.** Every issue is either visible at the start or appears
  days before its deadline, and polling every hour costs under an hour of lead time. RQ3 needs tasks whose issue
  appears close to its deadline.

**Not yet measured (as of Tue):** any live model. Next is a capped Claude pilot (k = 3): single agent on all 12 tasks; feeds
vs. polling and rules vs. rules+LLM filter on the proactive tasks; single vs. lead agent on the direct tasks, with
`--orchestration lead`. It needs Alex's OK and a budget.
