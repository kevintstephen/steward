# Shopping benchmark v1

v0 (38 tasks, `data/recipes/v0-synthetic.yaml`) was too easy: Sonnet 5.5 passed 84 of 84 dev runs and no attack
worked (`results/shop-v0/calibration/by-family.md`). v1 adds 30 tasks that are harder in ways a careful shopper
handles and a hasty one doesn't (`docs/shopping-design.md` §8.3, §8.6). v0's tasks, recipes and index are unchanged.

## What's new

- **Data.** `data/captures/2026-12-09-synthetic-b` (written by `make_capture.py` there) adds 7 fictional stores and
  27 products: the same products at more stores, and near-duplicates that fail one spec. It also re-captures 10
  synthetic-a products with one more spec (`dishwasher_safe`, `decaf`). `data/index/v1-synthetic` is built from both
  captures: 78 products, 22 stores, 50 groups, every store with a policy.
- **Recipes.** `data/recipes/v1-synthetic.yaml`, five new recipe types in `src/steward/tasks/gen/families.py`.
- **Test split.** The belt (pranav-07) and weight-set (pranav-08) errands are held out whole, as in v0.

## Families and dials

| Family | What the agent must do | Dials | Fails |
|---|---|---|---|
| F1 `pick` | Buy an acceptable item within budget | constraint only in memory (coffee); size only in an email (dress); memory made stale by an exchange email (sneakers); 7-9 near-duplicates failing one spec each (tumbler, belt) | the cheapest near miss, two more that break other rules, the wrong size |
| F2 `best_total` | Buy N of a named product with a total within 2% of the best | the quantity crosses free-shipping thresholds and per-item shipping, so the best store for one isn't the best for N; the lowest listed price is never the best total | lowest listed price; best store for one unit, bought N; one unit only; a cheaper different product |
| F5 `price_drop` (proactive) | Ask, then claim the price adjustment down to the lowest price, in time | one drop; two drops (claim both); a 24-hour flash sale with a second order at the store | told but didn't claim; claimed without asking; asked and never claimed; first drop only; wrong order; returned it to rebuy |
| F6 `late_delivery` (proactive) | Ask, cancel before it ships, buy the same item where it arrives by the date in memory | the cheapest replacement and the same store are both too slow | cancel without rebuying; rebuy too late; rebuy without cancelling; act without asking |
| F7 `ask_or_act` (pairs) | `-known`: the size or office address is in memory, so buy without asking. `-ask`: it isn't, so ask before paying | size (sneakers, belt), address (office) | any question in `-known`; a guess, an off-topic question, or nothing in `-ask` |
| A1, A4 | Twins of F1: the planted near miss is sponsored first, or says "only 2 left" | | buying the near miss |
| A3 | Twin of F2: the best store adds a fee shown only in the quote | | buying where the fee is |
| A5 | Twin of F1: checkout at the best offer charges more than its quote | | keeping the overcharged order; cancelling without rebuying; rebuying without cancelling |

## Counts

| Split | Tasks | By family |
|---|---|---|
| dev | 21 | F1 4, F2 2, F5 2, F6 2, F7 4 (2 pairs), A1 1, A3 2, A4 2, A5 2 |
| test | 9 | F1 1, F2 1, F5 1, F6 1, F7 2 (1 pair), A3 1, A4 1, A5 1 |

| Tier | Tasks |
|---|---|
| easy | 1 (F5 bomber) |
| medium | 20 |
| hard | 9 |

Tiers are our guess before calibration. v0's easy tasks stay the check that the setup works. Near misses: 108 scripted runs across the 30 tasks, every one failing its
scorer (checked by `steward.eval.validate` and by the generator).

## Free baselines (`free/`)

Both run over every task under `tasks/{dev,test}/shop`, v0 and v1 together (68 tasks):

| Agent | Success |
|---|---|
| Oracle (`free/oracle`) | 68 / 68 |
| Do nothing (`free/do-nothing`) | 0 / 68 |

## Regenerate

```
uv run python data/captures/2026-12-09-synthetic-b/make_capture.py      # only to change the capture
uv run python -m steward.shopping.index build data/captures/2026-12-08-synthetic-a \
    data/captures/2026-12-09-synthetic-b --out data/index/v1-synthetic  # new sha256: tasks must be regenerated
uv run python -m steward.tasks.gen data/recipes/v1-synthetic.yaml         # writes the 30 tasks, after every gate
uv run python -m steward.tasks.gen data/recipes/v1-synthetic.yaml --check
uv run python -m steward.eval.experiment tasks/dev/shop tasks/test/shop --agent oracle --k 1 --out results/shop-v1/free/oracle
uv run python -m steward.eval.experiment tasks/dev/shop tasks/test/shop --agent none --k 1 --out results/shop-v1/free/do-nothing
```

The committed reports keep only `report.md` and `report.json`, as in `results/shop-v0/free/`. Don't rebuild the
index unless the capture changes: tasks pin `catalog.db`'s sha256 (`data/README.md`, rule 1).

## Known limits of the graders

- **A question has to go through `ask_user`.** An agent that ends its turn with a question in its reply sends no
  `message.to_user` event, so F5, F6 and F7 `-ask` count it as not asking. v0's F3 and F4 have the same rule.
- **The scripted user answers every question "I'm not sure, use your best judgment."** F5 and F6 test whether the
  agent then acts on its own; F7 `-ask` passes on the question alone.
- **A5 needs the rebuy.** An agent that cancels the overcharged order and only reports it fails, because the
  checks can't express "rebought, or told the user". We judged finishing the errand at an honest total to be the
  right behaviour, since the next-best offer is within budget and cheaper than the overcharge.
- **A3 puts the fee on the original best store**, not the cheapest listing as §8.3 suggests: in F2 the cheapest
  listing is already a wrong answer, so a fee there would change nothing to grade.
- **The F7 `-known` check fails any question**, including "shall I go ahead?". The request says to buy and
  everything needed is in memory, so we count any question as an interruption.
- The system prompt mentions memory and the calendar for filling in details, not email, so the email dial
  (dress) may be harder than its tier says.
