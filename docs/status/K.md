# Lane K status (Agent & Authority)

A running digest for Pranav and Alex, newest first.

## Change shipping address from chat (branch `cursor/chat-shipping-address-45c1`)

During a Crossmint checkout the user can type a new shipping address in chat instead of only
editing the Wallet page. Steward calls `propose_shipping_address` (street, city, state, ZIP;
name/phone kept from the current Wallet address unless the user gives new ones). That shows an
offer-style card with **Current** (struck through after confirm) and **New**, Confirm / Decline,
then status + timestamp. Only Confirm runs `Wallet.save_address` (same validation and Crossmint
buyer-profile path as the Wallet page). An open real checkout is cancelled so shipping/tax get
re-quoted. The tool result tells the agent to ask about saving it in memory and to redo the
checkout. Safety unchanged: no silent model write, no `checkout` in the chat toolbox, Buy still
approves exact totals. Steps panel logs `address.change_proposed` / `address.change_decided`.
Rebased onto `main` after #133 (30-day session) and #134 (chat message order); those merged cleanly
with this branch.

## Crossmint sign-in lasts 30 days (branch `cursor/crossmint-30day-session-faa7`)

The Wallet stayed signed in only while the console process was up: the Stytch session JWT lived
in memory, and the page asked Stytch for a 60-minute session. Reloads and restarts signed you
out once that window passed.

**Now:** the page requests a 30-day Stytch session (`session_duration_minutes = 43200`). Stytch
keeps its `session_token` in the browser; on reload it refreshes the short-lived JWT and posts
it to the server again. The server also mirrors the current JWT to
`runs/console/crossmint-session.json` (gitignored, mode 0600, never logged); a restart restores
it while the JWT is still valid, and sign-out or expiry deletes the file. Open the console at
http://127.0.0.1:8329 so the origin matches Crossmint and Stytch.

**Kevin (dashboard, required once per environment):** in the Stytch Dashboard → **Frontend SDK**
(SDK Configuration) for **Test** and **Live**, set **maximum session duration** to at least
**43200** minutes (30 days). Without that, Stytch rejects or caps the 30-day request and sign-in
falls back to the shorter dashboard max. No Crossmint dashboard change.

## S4: the policy reader (branch `k/S4-policies`)

Stores' return and shipping terms now come from their own policy pages (`docs/capture-design.md` §12).

**How it works:**
- **Finding the pages:** Shopify's fixed `/policies/...` pages, otherwise the store's home-page links.
- **Reading them:** one model call per store, recording only what the pages state, each field with a quote.
- **The result:** a `StorePolicy`. Unstated fields keep the default and are listed in `unknown`.

**Two ways to run it:**
- `python -m steward.shopping.capture ... --policies` reads policies while capturing.
- `python -m steward.shopping.policies read data/captures/<id> --id <new-id>` adds them to an existing capture as
  a policies-only capture. Build the index from both.

**Checking them:** `python -m steward.shopping.policies verify <capture> --by <name>` shows each policy beside its
quotes to confirm or fix, and sets `verified_by`. `show` lists them.

**Pranav:** policy files are `{"policy": ...}` plus `sources`, `unknown`, `quotes` and `notes` beside it, so your
index reads them unchanged; a test builds an index with them. Small additions to the live code: `PageScan.links`
and a public `PageReader.get`. Tests: 18 new, 795 pass in the 3.10 sandbox (same two unrelated failures).

## S5: the capture command (branch `k/S5-capture`)

`python -m steward.shopping.capture` turns real errands into captures under `data/captures/<id>/`.
`docs/capture-design.md` explains what it's for and has the details.

**How it works.** It runs each errand's searches on Google Shopping, follows the top 10 results to every store
Google lists for them, and reads each store's page. The item you bought is read too.

**What it writes:**
- `pages/<offer_id>.json` in the shape Pranav's index builder reads, with each raw page beside it, gzipped;
- `errands.jsonl`: what each search surfaced and which product was bought;
- `searches.jsonl.gz`: the raw responses, with the key removed;
- `failures.jsonl` and a `manifest.json`.

**Options.** `--catalogs` also pulls each Shopify store's catalog, capped at 2,000 products. `--budget` caps the
billed SerpApi searches in a run, `--dry-run` shows the plan without spending, and rerunning the same `--id` resumes.

**Pranav:**
- Offer ids come from your `ids.offer_id(domain, store path)`, and stores are domains.
- Stock a page doesn't show is marked available, with a note beside the product.
- No policy files yet (S4), so the index's unverified default applies.
- A test builds an index from a capture and searches it.

Two small additions to the live code: `SerpApiSearch.record` (a hook for raw responses) and
`PageReader.shopify_catalog`. Tests: 16 new, 777 pass in the 3.10 sandbox (same two unrelated failures as before).

**First real run (about 30 SerpApi searches for one errand):**
`uv run --env-file .env python -m steward.shopping.capture data/errands/kevin-01.yaml --id 2026-12-08-kevin-a
--budget 40`, then `python -m steward.shopping.index build data/captures/2026-12-08-kevin-a --out data/index/v0`
and `python -m steward.shopping.index search data/index/v0 "merino crew socks"`.

## D2 decided: shopping data lives in this repo, under `data/`, for now

Captures go in `data/captures/<id>/` and built indexes in `data/index/<name>/`, committed like code (the repo is
private). `data/README.md` has the layout and rules:
- never change an index a task pins;
- commit `catalog.db` itself;
- gzip raw files, and keep every file under 100 MB;
- push each capture as you make it.

`.gitattributes` keeps those files out of line-by-line diffs and merges, and folds them in PR views. Before the
repo is ever made public, the data moves to its own repo and this repo's history gets rewritten. Next for me: S5,
the capture command, writing to that layout.

## Live search: keywords to a real checkout (branch `k/live-search-port`; S2, S3, S6)

The chat can find real products from a few words and get the store's exact total, without a
pasted link. Built on Pranav's S1 (`shopping/{models,backend,tools}.py`), which this branch
doesn't change. (An earlier version on `k/live-search` had its own S1; it's superseded.)

**Pranav:** S2 (search provider) is done here with SerpApi, so please don't build it again. It
was pushed before the claim, but on a branch that didn't reach `main`. Sorry for the overlap.

**What's new, all in `src/steward/shopping/live/`**
- `search.py` (S2): Google Shopping through SerpApi, plus Google's per-product store offers when a
  listing has no store link (most don't). Cached per query per day in `runs/shopping-cache/`,
  `usage.jsonl` counts billed searches, and the key is never saved. Listings without a dollar
  price are left out, since `Listing.price_cents` is required.
- `pages.py` (S3): reads the store's page: Shopify product JSON, then schema.org JSON-LD, then the
  page text read by the chat's model. robots.txt per RFC 9309, one request a second per store,
  public https only, redirects checked.
- `models.py`: what live adds to the shared model, kept here so S1 stays as it is:
  `LiveProduct` (a `Product` whose `policy` may be None and that has `notes`), `LiveVariant`
  (`available` may be None), and `CheckoutTotal` / `StoreQuestion` for live quotes, since
  Crossmint gives a total, not a breakdown. A default `StorePolicy` would claim "30-day free
  returns" for stores nobody checked; this says "not read" instead.
- `backend.py` (S6): `LiveBackend` implements `ShoppingBackend` with `post_purchase = False`.
  `live_tools` gives the chat Pranav's `shopping_search` and `shopping_product`, a live
  `shopping_quote` (it also takes the most to spend and the budget category), and
  `shopping_page` for pasted links. A live quote starts a Crossmint checkout on the variant's own
  link; the card and Buy click are unchanged.
- The chat gets these tools when a real store is set up and `SERPAPI_API_KEY` is set.

**Safety.** No new way to pay: a quote is a Crossmint checkout, bought only through
`offer_purchase` and your Buy click, with the existing caps, rules, approval and one-payment
guard. The card's total and link come from Crossmint's run, not from the model. Store text sent
to Crossmint's agent is cut short and kept on one line. An independent review found no money-path
problems, and its other findings are fixed and tested.

**Tried live:** `python -m steward.shopping.live.search "merino crew socks" --offers` returned 40
listings and the store links for the first one. Every listing came without a direct store link,
so each `shopping_product` costs one extra SerpApi search for Google's offers.

**Not done yet:** the policy reader (S4) and capture command (S5). The page-text fallback uses the
chat's model, not a cheap one. How many stores Crossmint can check out at is unknown until the
probe (S13). Tests ran on Python 3.10 with a small shim (692 pass); two existing tests fail there
and look unrelated (3.10's `fromisoformat`; a date-dependent My rules test).

## Design: real-shopping benchmark and live checkout (branch `k/shopping-design`)

`docs/shopping-design.md` proposes the next phase: a frozen slice of real shopping (captured search results,
product pages and store policies) that the agent searches by keyword, a benchmark of 80–100 tasks on top of it,
and a live pipeline from keyword to Crossmint checkout. The work is split into 17 packages (§10) with suggested
owners by lane. S1 (data model and tool interface) lands first so the rest can start in parallel. Please claim
packages in §10 and weigh in on the decisions in §13.

Also: `k/spending-policy` (below) is merged; `main` is at the same commit.

## A simpler console, and the Wallet in the app (same branch)

**The console** (`python -m steward.console`) now opens to a chat, Claude-style: the conversation in
the middle, and what Steward did (steps, and a summary with spending and grades) on the right. The
sidebar has Wallet, Rules, your chats (saved ones from earlier sessions open read-only), and test
runs as past conversations: this session's runs, saved runs and the Nov 4 samples. The + next to
Test runs lists every task to run, Free or Live. Each view has its own address (`#/wallet`,
`#/rules`, `#/chat/<id>`, `#/test/<task>`, `#/replay/<run>`), so reloading keeps your place.

**The Wallet page** replaces pasting ids from Crossmint's app. You sign in with an email code
(Stytch), add a card in Crossmint's card form (a secure frame: the number never reaches Steward),
and save a shipping address (a Crossmint buyer profile). "Check my card" makes a $1.00 approval
at a test store, runs your bank's check if it asks, and withdraws it.
- `web/wallet.jsx` holds Crossmint's React components and Stytch's client, built into
  `console/static/wallet.js` (committed; `npm install && npm run build` in `console/web` to change it).
- The server keeps the session's JWT in memory and in `runs/console/crossmint-session.json`
  (gitignored), and calls Crossmint as you: client key, JWT, and the console's origin, like
  Crossmint's quickstarts (`CrossmintApi` in `commerce/crossmint.py`). Stytch sessions are
  requested for 30 days; see the newest note above for the dashboard max Kevin must set.
- Each Buy on a real store's card gets its own payment approval (an order intent) for that exact
  total and store, made at the click (`ChatSession.authorize`). If the bank wants to confirm, the
  page shows it, and Buy pays only once the approval is ready and matches the card, the total and
  your card on file. Caps and your rules are checked before asking the bank. Unused approvals are
  withdrawn. All the earlier guards stay: one decision at the click, the in-flight pause, pay once.
- Pranav: `CrossmintClient` now takes a `CrossmintApi` (client key and JWT) instead of the server
  key and `x-crossmint-user-id`, since Crossmint answers user-scoped calls only that way. Your
  merchant logic in `UniversalCheckout` is unchanged; its runs now also keep the store's
  `merchant` details for the approval.

**One-time setup, staging first (no real money):**
1. Crossmint staging console (staging.crossmint.com/console), API keys: a **client** key with
   scopes `agent-checkouts.create`, `.read`, `.update`, `.cancel`,
   `agent-checkouts.buyer-profiles.create`, `.read`, `.update`, `payment-methods.create`, `.read`,
   `.update`, `order-intents.create`, `.read`. Add `http://127.0.0.1:8329` to its allowed origins.
2. Stytch dashboard, Test environment: enable the Frontend SDK, add `http://127.0.0.1:8329` to its
   authorized domains, turn on Email OTP, and set the Frontend SDK **maximum session duration** to
   at least **43200** minutes (30 days). In Crossmint's console, add this Stytch project under
   3P Auth providers.
3. `.env`: `CROSSMINT_CLIENT_API_KEY=ck_staging_...` and `STYTCH_PUBLIC_TOKEN=public-token-test-...`.
   Restart the console and open http://127.0.0.1:8329 (not localhost: the origin must match).
4. Wallet: sign in, add the test card 4242 4242 4242 4242 (any future date, any CVC), save an
   address, and press Check my card. Staging has no store checkouts, so chats stay sandbox-only.

**For a real purchase:** the same in production: a `ck_production_` key (same scopes and origin),
Stytch's **Live** environment (`public-token-live-`, same SDK settings, registered in Crossmint's
production console), and a real low-limit card. Then turn on Real purchases on the Wallet, paste a
small store's product link in a chat, and click Buy.

**Follow-up (same branch):**
- The Wallet's shipping address is the one address for every order. It's saved without signing
  in, goes to the chat each turn (memory's "home" and a "Ship to" line in the context), and to
  Crossmint as the buyer profile once you're signed in. The chat no longer starts with a made-up
  address. Phones go to Crossmint as +1XXXXXXXXXX (it refused other formats).
- Real purchases are one On/Off switch on the Wallet (the page asks you to confirm On). No more
  `STEWARD_REAL_PURCHASE` or typing BUY. The switch can't turn on until you're signed in with
  production keys and the address and card are set; it says what's missing.
- The offer card: a short title from the agent (`offer_purchase` takes `title`), "Ships to", a bar
  for the category's budget (spent, this purchase, left after), and no repeated lines.

## Real purchases through Crossmint (same branch) (superseded by the Wallet page above)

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

The pasted-ids wallet and its setup steps are replaced by the Wallet page (above).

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
