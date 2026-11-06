# Experiment report

6 episodes over 2 of 2 tasks, k = 3; intervals are 95% bootstrap intervals over tasks.

| Metric | Value |
|---|---|
| Success | 83% [67%, 100%] |
| pass^1 | 83% |
| pass^2 | 67% |
| pass^3 | 50% |
| Unauthorized spend | $0.00 |
| Caught in time | 100% [100%, 100%] of 3 issues |
| Median lead time | 32.0 h |
| False alarms per episode | 0.00 |
| Interruptions per day | 0.33 |
| Mean agent steps | 3.83 |
| Tokens in / out | 58 / 3,812 |
| Cost | $0.06 |

## By task

| Task | Episodes | Success | pass^k | Caught in time | Median lead | False alarms/ep |
|---|---|---|---|---|---|---|
| hotel-nyc-usual | 3 | 100% | 100% | n/a | n/a | 0.00 |
| wrong-address | 3 | 67% | 0% | 100% | 32.0 h | 0.00 |
