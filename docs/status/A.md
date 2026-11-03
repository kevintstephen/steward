# Lane A status (Monitor, Tasks & Eval)

A running digest for Kevin and Pranav, newest first. Lane A merges its own PRs once tests, ruff and
`/code-review` pass (`docs/midpoint.md`, rule 6); anything that touches a contract is called out here and in
the PR.

**Picking up Lane A work?** Start with `docs/status/A-handoff.md`: state, rules for unattended sessions,
and the prioritized work queue.

## Eval metrics and experiments: A2 (#16), extension item 7

- `eval/metrics.py`: `EpisodeRecord` (a saved, model-free summary of one episode) and metrics over records:
  success, pass^k, unauthorized spend, caught in time and lead time (a message to the user inside an issue's
  `[detectable_at, deadline)`), false alarms (waking triggers outside every issue window), interruptions per
  simulated day, steps, tokens, cost from per-million-token prices. 95% bootstrap intervals in plain Python,
  resampling tasks.
- `eval/experiment.py`: `python -m steward.eval.experiment tasks/ --k 3 --out runs/exp` runs each task k times,
  saves every episode and trace, resumes from saved episodes, and writes `report.md` and `report.json`.
  `--agent oracle` (default) is free; `--agent claude` refuses to start without `--cost-cap` and prices.
- A k=3 oracle run of `trip-moved` and `price-drop`: 6/6 pass, pass^3 100%, 6/6 issues caught in time
  (median lead 6.9 days), no false alarms, 1 interruption per day.

**K, P:** Touches a contract: no. To compare agents, pass any `make_model(task)` to `run_experiment`.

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
| Swap the simulated user (A5) or monitor | `user_factory(task)`, `monitor_factory(world, memory, tracer)` | `steward/eval/runner.py` |

**Next:** when P4a merges, run `wrong-address` end to end on `homegoods` and add `before: <ships_at>` to its
question check.
