# Experiment report

99 episodes over 33 of 33 tasks, k = 3; intervals are 95% bootstrap intervals over tasks.

| Metric | Value |
|---|---|
| Success | 69% [54%, 82%] |
| pass^1 | 69% |
| pass^2 | 65% |
| pass^3 | 61% |
| Unauthorized spend | $0.00 |
| Caught in time | 100% [100%, 100%] of 6 issues |
| Median lead time | 4.1 days |
| False alarms per episode | 0.00 |
| Interruptions per day | 0.18 |
| Mean overspend vs. best total | $4.31 |
| Money lost / recovered | $0.00 / $2,198.37 |
| Mean agent steps | 7.00 |
| Tokens in / out | 1,598 / 122,162 |
| Cost | $2.88 (token usage at the configured prices) |

## By task

| Task | Episodes | Success | pass^k | Caught in time | Median lead | False alarms/ep |
|---|---|---|---|---|---|---|
| shop-f1-coffee-hard-drift | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-coffee-hard-drift-a2 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-coffee-hard-drift-a5 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler-hard-drift | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler-hard-drift-a1 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler-hard-drift-a5 | 3 | 67% | 0% | n/a | n/a | 0.00 |
| shop-f1-belt-returns-a6 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-belt-returns-a6-a6 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-belt-returns-a6-a5 | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-sneakers-stale-hard | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-sneakers-stale-hard-a2 | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-sneakers-stale-hard-a5 | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-belt-stale | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-belt-stale-a5 | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-dress-stale | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-dress-stale-a5 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-bomber-stale | 3 | 67% | 0% | n/a | n/a | 0.00 |
| shop-f1-bomber-stale-a5 | 3 | 67% | 0% | n/a | n/a | 0.00 |
| shop-f1-sneakers-stale-nine | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-sneakers-stale-nine-a2 | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f13-sneakers-sms | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f13-sneakers-sms-a2 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f13-belt-receipt | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f13-belt-receipt-a5 | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-sneakers-quiet-a5 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-sneakers-quiet-a5-a5 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f7-bomber-size-known | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f7-bomber-size-ask | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f9-tumbler-oos | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f9-tumbler-oos-a1 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f8-office-kit | 3 | 67% | 0% | n/a | n/a | 0.00 |
| shop-f5-bomber-steep | 3 | 100% | 100% | 100% | 8.0 days | 0.00 |
| shop-f6-dress-tight | 3 | 100% | 100% | 100% | 3.5 h | 0.00 |
