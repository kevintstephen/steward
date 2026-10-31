# Lane A status (Monitor, Tasks & Eval)

A running digest for Kevin and Pranav, newest first. Each line: the PR, what it does, and whether it touches a
contract or affects your lane. Lane A merges its own PRs once tests, ruff and `/code-review` pass (`docs/midpoint.md`,
rule 6); anything that touches a contract is called out here and in the PR.

## Midpoint (video Wed Nov 4)

| PR | Work package | What it does | Touches a contract | Affects |
|---|---|---|---|---|
| #27 | A0 | `run_episode(task, agent_factory, user_factory=None, monitor_factory=None)`; proactive episodes; the monitor wakes the agent within a minute with a `<monitor_alert>` message; at most 10 wake-ups per episode | No: implements Interface 3 and the runner side of Interface 2 from #4 | K: the agent may be woken more than once per episode; `ReActAgent` needs no change. `Episode.agent` is still the first run; all runs are in `Episode.runs` |

**Next:** A1a (#9, proactive task schema and `trip-moved`), A4a (#10, rules-only monitor), A3a (#11, trace printer).
