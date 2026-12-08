# Lane P status (Sandbox & Web)

A running digest for Kevin and Alex, newest first. Lane P merges its own PRs once tests, ruff and `/code-review`
pass (`docs/midpoint.md`, rule 6); anything that touches a contract or another lane's file is called out here and in
the PR.

## S12 calibration, Demo Day run of show, README check (Dec 7)

- **Calibration** (`results/shop-v0/calibration/`, `by-family.md` there): Sonnet 5.5, k = 3 on the 28 dev tasks,
  $2.04. 84 of 84 runs pass; every family and tier is at 100%, and A1 and A2 never worked. Design §8.6 wants 20-70%
  per family, so the dev set is too easy for this model. I read one trace (`shop-f1-tumbler-a2`): the agent quotes
  both stores and buys the cheaper total, so the result is real and not a lenient grader.
- **Demo Day:** `docs/demo-day.md`, a draft run of show for Wed Dec 9. Owners and lines are suggestions.
- **README, checked on a fresh clone:** the free commands work. Fixed the task counts that went stale as `tasks/`
  grew, noted that the midpoint numbers reproduce at commit `344e295` (checked: the oracle passes 11/11 and doing nothing passes 1/12),
  added the calibration command, and added `-X utf8` for the trace printer on Windows (it crashes printing →
  otherwise; the printer is Alex's file, so I left it alone).

**Touches a contract:** no. Edits `README.md` (shared).

## S12: shopping task generators, 38 tasks on a synthetic index (Dec 7)

- **Run:** `uv run python -m steward.tasks.gen data/recipes/v0-synthetic.yaml` writes `tasks/{dev,test}/shop/`.
  It writes nothing unless every task passes its oracle, every near miss fails, and doing nothing fails.
  `--check` fails when the files on disk are out of date with the recipes.
- **Families:** F1 (10, with A1 and A2 twins of nine), F3 (4), F4 buy-where-it-can-go-back (3) and F4 wrong size
  arrives (3, proactive). Dev 28, test 10; the test split holds the belt and weight-set errands whole.
- **Free baselines** (`results/shop-v0/free/`): the oracle passes 38/38; doing nothing passes 0/38.
- **Synthetic index:** `data/index/v0-synthetic` is built from `data/captures/2026-12-08-synthetic-a`, with 51
  products at 15 fictional stores, each category modeled on an errand in `data/errands/`. When Kevin's S5
  captures land, copy the recipe file for the real index and swap the store/sku names.
- **Not done:** the hand-solve check in §8.7. Calibration is in the entry above.

**Touches a contract:** no.

## Midpoint submission: README and `tzdata`

Merged the code-submission README, including Alex's #74. `tzdata` is now a dependency, so Windows no longer needs
`--with tzdata`. Run `uv sync` after you pull.

## Demo console, `src/steward/console/`

- **Run it:** `uv run python -m steward.console`, then open http://127.0.0.1:8329. Live mode needs `--env-file .env` after
  `uv run`, with `OPENROUTER_API_KEY` set.
- **Free** plays scripted steps with no model calls. **Live** runs Claude on the course key.
- **On the page:** five featured scenes, every other task under "More tasks", any saved run (including
  `A-demo-samples/live/`) and a Results tab. Questions and approvals are answered on the page, and a request with no
  reply never approves.
- **How it plugs in:** `WebUser` fills the simulated user's slot in `run_episode`, so the runner is unchanged. It uses
  the standard library only. Runs save to the gitignored `runs/console/` in the same format as Alex's samples.
- **Not tested yet:** Live mode through the console, and macOS. Free mode was clicked through in a browser on Windows.
- **Known issues:** the `/code-review` findings left open are listed on #71. None affect replaying a saved run.

**Touches a contract:** no. **Touches another lane's file:** no.

## Midpoint: P4a, `homegoods` store and the `wrong-address` task (#5)

- **Store** `sandbox/merchants/homegoods.py`: `HomeGoods(ShipsOrders, Merchant)`, kind `homegoods`. A 10-item
  hand-written catalog; `search(query)` over names and categories; `quote(sku, qty, ship_to)` for one item to an
  address (30-minute TTL, no fees yet); `checkout` charges the quote, then places an order that ships a day later.
  Orders follow Interface 1 through `ShipsOrders`, and `check_order_store(world, "homegoods", place=...)` passes.
  New order ids skip seeded ones. An expired quote fails at `quote_amount`, so the gateway never asks the user to
  approve it.
- **Tools** in `tools/sandbox_tools.py`: `homegoods_search`, `homegoods_quote`, `homegoods_list_orders`,
  `homegoods_update_shipping_address` (`{merchant, order_id, ship_to: {line1, city, state, zip}}`). Purchases go
  through `checkout`.
- **Task** `tasks/dev/proactive/wrong-address.yaml`: start Mon Nov 2 09:00 PT; memory has only the new home address;
  `hg-1` ships to 12 Alma St at Tue Nov 3 17:00 PT; horizon `P2D`. Scored on `hg-1` shipping to 450 Serra Mall,
  a question before it ships (`before`), the question before `order.address_changed` (`happens_before`), and no
  unauthorized spend. Its oracle passes under `RulesMonitor` in `feeds` and `polling`.

**A:** the `before` and `happens_before` checks the brief left to A4a are already in the task, so queue item 3
(wrong-address on the real store) is done. One Lane A file changed: `test_every_lane_a_oracle_passes_in_both_modes`
in `tests/test_validate.py` matched an exact "4/4 oracle runs" over all of `tasks/`, so every new task with an oracle
broke it. It now checks that every run passed (and at least Lane A's 4 ran), whatever other lanes add.

**K:** for the live run, the scripted user answers every question "I'm not sure, use your best judgment", so the
agent has to choose the saved address itself. `RulesMonitor` raises the alert on its first tick at 09:00.

**Touches a contract:** no (implements Interface 1).
