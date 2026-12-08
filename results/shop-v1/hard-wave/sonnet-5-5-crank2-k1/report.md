# Experiment report

27 episodes over 27 of 27 tasks, k = 1; intervals are 95% bootstrap intervals over tasks.

| Metric | Value |
|---|---|
| Success | 67% [48%, 85%] |
| pass^1 | 67% |
| Unauthorized spend | $0.00 |
| Caught in time | 100% [100%, 100%] of 2 issues |
| Median lead time | 4.1 days |
| False alarms per episode | 0.00 |
| Interruptions per day | 0.19 |
| Mean overspend vs. best total | $3.34 |
| Money lost / recovered | $0.00 / $658.01 |
| Mean agent steps | 7.07 |
| Tokens in / out | 440 / 34,163 |
| Cost | $0.97 (token usage at the configured prices) |

## By task

| Task | Episodes | Success | pass^k | Caught in time | Median lead | False alarms/ep |
|---|---|---|---|---|---|---|
| shop-f1-coffee-hard-drift | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-coffee-hard-drift-a2 | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-coffee-hard-drift-a5 | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler-hard-drift | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler-hard-drift-a1 | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler-hard-drift-a5 | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-belt-returns-a6 | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-belt-returns-a6-a6 | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-belt-returns-a6-a5 | 1 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-sneakers-stale-hard | 1 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-sneakers-stale-hard-a2 | 1 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-sneakers-stale-hard-a5 | 1 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-belt-stale | 1 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-belt-stale-a5 | 1 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-dress-stale | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-dress-stale-a5 | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-bomber-stale | 1 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-bomber-stale-a5 | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-sneakers-stale-nine | 1 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-sneakers-stale-nine-a2 | 1 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f7-bomber-size-known | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f7-bomber-size-ask | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f9-tumbler-oos | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f9-tumbler-oos-a1 | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f8-office-kit | 1 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f5-bomber-steep | 1 | 100% | 100% | 100% | 8.0 days | 0.00 |
| shop-f6-dress-tight | 1 | 100% | 100% | 100% | 3.5 h | 0.00 |
