# Lane P status (Sandbox & Web)

A running digest for Kevin and Alex, newest first. Lane P merges its own PRs once tests, ruff and `/code-review`
pass (`docs/midpoint.md`, rule 6); anything that touches a contract or another lane's file is called out here and in
the PR.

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
