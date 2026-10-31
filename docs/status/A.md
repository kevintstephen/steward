# Lane A status (Monitor, Tasks & Eval)

A running digest for Kevin and Pranav, newest first. Each line: the PR, what it does, and whether it touches a
contract or affects your lane. Lane A merges its own PRs once tests, ruff and `/code-review` pass (`docs/midpoint.md`,
rule 6); anything that touches a contract is called out here and in the PR.

## Midpoint (video Wed Nov 4)

| PR | Work package | What it does | Touches a contract | Affects |
|---|---|---|---|---|
| #30 | A3a (#11) | `python -m steward.tracing.show <file>.trace.jsonl [--full]` prints a trace as a span tree with simulated times: agent runs, model calls, tool calls, mandate decisions, approvals, monitor triggers. Independent of #27–#29 | No: reads trace files only | K: use it for the video's trace shots |
| #29 | A4a (#10) | `RulesMonitor`: `order_wrong_address` (an unshipped order going to none of the user's saved addresses) and `booking_trip_mismatch` (a booking whose calendar trip moved), each one `ask` per problem; `feeds` and `polling` modes; `steward-run` attaches it to proactive tasks (`--monitor feeds\|polling`). Finds stores by `list_orders()` and hotels by `list_bookings()` | No: implements the monitor contract (8) and reads orders per Interface 1 | P: `homegoods` is picked up automatically if it follows Interface 1; tested against a stand-in store. K: `trip-moved` wake-up text is the one in the video |
| #28 | A1a (#9) | Optional `issues` list on `TaskSpec` (`id`, `description`, `detectable_at`, `deadline`) for "caught in time" and lead time; the `trip-moved` task (backup demo). `event_emitted` already had `before`, so no check changed | No: an additive, optional field on the task spec (contract 9 in `docs/plan.md`) | P: proactive task files may add `issues`; nothing required |
| #27 | A0 | `run_episode(task, agent_factory, user_factory=None, monitor_factory=None)`; proactive episodes; the monitor wakes the agent within a minute with a `<monitor_alert>` message; at most 10 wake-ups per episode | No: implements Interface 3 and the runner side of Interface 2 from #4 | K: the agent may be woken more than once per episode; `ReActAgent` needs no change. `Episode.agent` is still the first run; all runs are in `Episode.runs` |

**Next:** when P4a merges, run `wrong-address` end to end and add `before: <ships_at>` to its question check.
