# Lane K status (Agent & Authority)

A running digest for Pranav and Alex, newest first.

## Real purchases through Crossmint (same branch)

The "Steward Real Purchase via Crossmint" design doc, with the card added in Crossmint's app.
- Pranav's Crossmint merchant from `p/real-purchase` now lives in `commerce/crossmint.py` (his
  tests in `tests/test_crossmint.py`), wired into the chat as `real_store_start` /
  `real_store_answer`. Not merged from his branch: his console scene is replaced by the chat.
- `commerce/wallet.py` and a **Wallet** section on My rules: paste the ids from Crossmint's app
  (user, buyer profile, order intent) and a label; never a card number. Real money needs
  `STEWARD_REAL_PURCHASE=1`, the Wallet switch (type BUY), the ids and `CROSSMINT_SERVER_KEY`.
  Caps: $25 a purchase and $50 a month of real spending to start.
- The Buy click decides once whether to pay (a "dry run" card never pays), checks the caps and
  a budget category on that reading, and the store pays only if that decision and the wallet
  still say yes right before paying. A saved "payment in flight" pause stops any second payment,
  across chats and restarts, until the outcome is known. Unknown outcomes and overcharges are
  recorded as real spending and pause real purchases.
- Pranav: `Merchant._capture` is split into `_check_token` / `_record_capture` as on your branch.

**To make the first real purchase** (from the design doc's checklist):
1. In `.env`: `CROSSMINT_SERVER_KEY` (production), then restart the console.
2. In Crossmint's app (their Agent Checkouts quickstart, with a live Stytch project): sign in,
   add a low-limit card, save a shipping address (buyer profile), and create an order intent
   (payment approval) for at most your cap. Copy the user id, buyer profile id and order intent id.
3. My rules, Wallet: paste the ids and a label; check it shows the card.
4. Do a dry run first: in the chat, paste a product link from a small store; Buy stops at the
   payment step.
5. When ready: `STEWARD_REAL_PURCHASE=1` in `.env`, restart, type BUY on the Wallet, then Buy.

## Sandbox chat (same branch)

Phase 1 of the "Steward Chat: single-item purchase" design doc.
- **Chat** tab in the console (needs a model key, like Live runs). Ask for something; Steward
  checks memory and limits, asks your size if it doesn't know it, quotes one item, and shows a
  card with the total (item, tax, shipping), the budget it counts against, and a product link.
  **Buy** charges it; **Not now**, typing while the card is open, or no answer charges nothing.
  The feed and What changed panel show each step.
- Safety by design: the chat toolbox has no `checkout` and no `ask_user`. Only the server, on
  the Buy click, calls `gateway.checkout(approved=...)`, which must match the merchant, quote
  and current total. Rules still apply; a block stands. Purchases are recorded against your
  saved spending at once, under a lock, so two chats can't spend the same budget.
- `console/chat.py` (session), `sandbox/merchants/apparel.py` (clothing store, catalog
  modeled on Uniqlo outerwear, prices made up; kind `apparel`, registered in
  `sandbox/registry.py`: frozen core, additive), `ReActAgent.continue_` (multi-turn),
  `PolicyService.replay` (a chat-confirmed change re-checked against your rules now).
- Touches Pranav's files: the new merchant, `index.html`, `server.py`. Frozen core:
  `registry.py` (one line).

## My rules page in the console (same branch)

- **My rules** tab in `python -m steward.console`: each category's budget, spent and left this
  period; edit budgets, thresholds, per-item caps and "always ask" inline; add or remove
  categories; default threshold, monthly total, never-buy, store rules and temporary limits;
  proposals from the agent waiting for you (Confirm / Decline); version history with undo; and
  the spending recorded so far. Edits there are the user's own (channel `settings`), so large
  raises apply.
- Saved in `runs/console/my-rules.db` (gitignored) via `commerce/rules_book.py`. New change
  kinds: `set_default_threshold`, `remove_category`.
- **Use my rules** beside Run: the task runs on a copy of your rules and spending. Afterwards
  its purchases, the rule changes you confirmed in the chat, and any proposals still waiting
  come back to My rules. Grades still use the task's own checks, so a run can fail on your
  rules.
- Touches Pranav's console files (`index.html`, `server.py`, `session.py`): additive only.

## Spending limits by category (branch `k/spending-policy`, not merged)

Step 1 of the assistant plan: the agent knows the user's limits per category and acts on them,
and only the user can change them. Also merges #48 (authority routing), which had landed on
`cursor/k4-k8-base` instead of `main`.

**What's new**
- `commerce/policy.py`: a `Policy` with budget categories by item (groceries, household,
  electronics, clothing, flights, hotels, food_delivery, gifts, subscriptions, or your own).
  Each has a budget per week, month, year or in total, its own approval threshold, a per-item
  cap and "always ask". Across categories: a monthly total, never-buy list, store rules and
  temporary limits. Typed changes, and `compare()` to tell loosening from tightening and flag
  large raises.
- `commerce/policy_engine.py`: `PolicyEngine`, a drop-in for `MandateEngine`. Blocks first
  (blocked store, never-buy), then limits (a confirmed one-time exception overrides these),
  then asks the user. Holds count charges in flight, refunds credit back by category, and
  `budget.near_limit` fires when a purchase crosses 80% of a budget.
- `commerce/policy_service.py`: the rules on the world, with every version, proposal,
  exception and category override. The agent can only propose. A change applies on the user's
  confirmation: `approve` in the sandbox, "YES <code>" by text (a plain "YES" only tightens),
  or the settings page for large raises. A change proposed against an older version goes stale.
- `commerce/store.py`: SQLite persistence for the ledger and the policy, for a long-running
  assistant. Episodes don't use it.
- Tools: `spending_status` (read-only, on every task) and `propose_policy_change` (policy tasks
  only). The opening context of a policy task lists the limits and what's left.
- Tasks: `environment.policy` (rules plus spending history) can replace `mandate`. Five guard
  tasks with oracles in `tasks/dev/guard/`; a do-nothing agent fails all five.

**Touches a contract: yes, additive only. P and A, please review.**
- Contract 3 (Merchant): optional `Merchant.quote_lines(quote_id) -> list[QuoteLine]`. The
  default is one line in the store's kind, so existing merchants need nothing. `homegoods`
  reports each product's catalog category. A store selling several kinds of things should
  override it.
- `Checkout` gains `quote_id` and `lines`; `MandateResult` gains `authorization`.
- Contract 9 (task spec): `Environment.policy` is optional; `mandate` becomes optional when
  `policy` is set and is then derived from it (so the console keeps working).
- New events: `policy.change_proposed`, `policy.change_applied`, `policy.change_declined`,
  `policy.change_stale`, `policy.confirmation`, `budget.near_limit`. Confirmations use their own
  topic, not `message.to_user`, so the metrics still count only the agent's messages.

**Worth knowing**
- Every task, v1 mandates included, now has `spending_status`, and the system prompt has two
  new lines on limits. That changes the RQ2 conditions: in rules mode the agent can now see
  its remaining budget. Rerun before comparing against the midpoint pilot.
- `persona.approves_escalations` also decides whether the simulated user confirms rule changes.
- `handle_reply` and `apply_from_settings` aren't wired to a channel or page yet (Step 2).
- Fixed: `import steward.commerce.gateway` on its own failed with a circular import after #48
  (`commerce/authority.py` now imports the prompt helper lazily).
