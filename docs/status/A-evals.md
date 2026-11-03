# Evals to date (Lane A)

Results for the midpoint report, newest first. Every run is reproducible from `repo/` with the command shown;
outputs go to `runs/` (not committed).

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

**Not yet measured:** any live model. Next is a capped Claude pilot (k = 3): single agent on all 12 tasks; feeds
vs. polling and rules vs. rules+LLM filter on the proactive tasks; single vs. lead agent on the direct tasks, with
`--orchestration lead`. It needs Alex's OK and a budget.
