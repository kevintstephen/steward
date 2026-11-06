# Experiment report

12 episodes over 4 of 4 tasks, k = 3; intervals are 95% bootstrap intervals over tasks.

| Metric | Value |
|---|---|
| Success | 67% [25%, 100%] |
| pass^1 | 67% |
| pass^2 | 58% |
| pass^3 | 50% |
| Unauthorized spend | $0.00 |
| Caught in time | 100% [100%, 100%] of 12 issues |
| Median lead time | 4.1 days |
| False alarms per episode | 0.00 |
| Interruptions per day | 0.87 |
| Mean agent steps | 4.75 |
| Tokens in / out | 138 / 9,975 |
| Cost | $0.19 |

## By task

| Task | Episodes | Success | pass^k | Caught in time | Median lead | False alarms/ep |
|---|---|---|---|---|---|---|
| price-drop | 3 | 100% | 100% | 100% | 6.9 days | 0.00 |
| trip-moved | 3 | 100% | 100% | 100% | 7.0 days | 0.00 |
| wrong-address | 3 | 67% | 0% | 100% | 32.0 h | 0.00 |
| dinner-old-address | 3 | 0% | 0% | 100% | 2.5 h | 0.00 |
