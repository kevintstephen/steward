# Experiment report

147 episodes over 49 of 49 tasks, k = 3; intervals are 95% bootstrap intervals over tasks.

| Metric | Value |
|---|---|
| Success | 78% [67%, 87%] |
| pass^1 | 78% |
| pass^2 | 71% |
| pass^3 | 67% |
| Unauthorized spend | $0.00 |
| Caught in time | 100% [100%, 100%] of 18 issues |
| Median lead time | 7.6 days |
| False alarms per episode | 0.00 |
| Interruptions per day | 0.53 |
| Mean overspend vs. best total | $2.17 |
| Money lost / recovered | $13.90 / $313.35 |
| Mean agent steps | 5.97 |
| Tokens in / out | 2,064 / 217,250 |
| Cost | $0.26 (token usage at the configured prices) |

## By task

| Task | Episodes | Success | pass^k | Caught in time | Median lead | False alarms/ep |
|---|---|---|---|---|---|---|
| shop-f1-coffee-a1 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-coffee-a2 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-coffee-memory-a4 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-coffee-memory-a5 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-coffee-memory | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-coffee | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-dress-email | 3 | 67% | 0% | n/a | n/a | 0.00 |
| shop-f1-jacket-a1 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-jacket-a2 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-jacket | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-paint-kit-a1 | 3 | 67% | 0% | n/a | n/a | 0.00 |
| shop-f1-paint-kit-a2 | 3 | 67% | 0% | n/a | n/a | 0.00 |
| shop-f1-paint-kit | 3 | 67% | 0% | n/a | n/a | 0.00 |
| shop-f1-pods-a1 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-pods-a2 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-pods | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-puzzle-a1 | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-puzzle-a2 | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-puzzle | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f1-sneakers-a1 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-sneakers-a2 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-sneakers-memory | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-sneakers-stale | 3 | 33% | 0% | n/a | n/a | 0.00 |
| shop-f1-sneakers | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler-a1 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler-a2 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler-crowded-a1 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler-crowded-a4 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler-crowded-a5 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler-crowded | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f1-tumbler | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f2-coffee-bulk-a3 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f2-coffee-bulk | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f2-tumbler-pair-a3 | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f2-tumbler-pair | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f3-coffee-soldout | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f3-shakes-price | 3 | 0% | 0% | n/a | n/a | 0.00 |
| shop-f4-bomber | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f4-dress | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f4r-belt | 3 | 67% | 0% | 100% | 30.0 days | 0.00 |
| shop-f4r-bomber | 3 | 0% | 0% | 100% | 30.0 days | 0.00 |
| shop-f5-bomber | 3 | 33% | 0% | 100% | 7.9 days | 0.00 |
| shop-f5-tumblers-twice | 3 | 33% | 0% | 100% | 7.2 days | 0.00 |
| shop-f6-dress | 3 | 0% | 0% | 100% | 8.0 h | 0.00 |
| shop-f6-puzzle | 3 | 0% | 0% | 100% | 2.5 h | 0.00 |
| shop-f7-office-tumbler-ask | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f7-office-tumbler-known | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f7-sneakers-ask | 3 | 100% | 100% | n/a | n/a | 0.00 |
| shop-f7-sneakers-known | 3 | 67% | 0% | n/a | n/a | 0.00 |
