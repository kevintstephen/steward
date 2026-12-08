# Demo Day manual tests: Telegram receipts and /bench

These follow T1–T4 in `A-manual-tests.md` (T4 there is package tracking, so these are T5 and T6). Both need T1
(the phone linked) and the bridge started with `uv run --env-file .env python -m steward.telegram`, which also
serves the console page. A console started on its own with `python -m steward.console` is a separate process: its
purchases don't send receipts.

| ID | What | Needs | Time | Automated cover |
|---|---|---|---|---|
| T5 | Telegram: purchase receipts | T1, the console page open next to the phone | 3 min | `test_telegram_receipts.py` (Telegram Buy, console-page Buy, Not now, off switch, unlinked, real money, one per order) |
| T6 | Telegram: `/bench` | T1 | 1 min | `test_telegram_receipts.py` (top five, new and missing fields, URL footer, missing file, stranger refused) |

## T5. Telegram: purchase receipts

**Setup:** T1. When the bridge starts, it prints `Purchase receipts: on, for sandbox orders
(STEWARD_TELEGRAM_RECEIPTS=0 turns them off).` The console page open at http://127.0.0.1:8329.

1. On the phone, send `buy me a black down jacket in M` and tap **Buy** on the card.
2. On the console page, start a new chat, ask for `merino crew socks under $25` and click **Buy** there.
3. Tap **Not now** on the next card you get, on either side.
4. Optional: stop the bridge, start it again with `STEWARD_TELEGRAM_RECEIPTS=0` in front of the command, and buy
   something on the console page.

**Expected:**
- Step 1: the card changes to "Bought. Order …, $X charged.", then one more message, the receipt, for example:
  "Bought Ultra Light Down Jacket (Black, size M) for $84.14 at Uniqlo (sandbox). Order ap-2." and on the next
  line "Within your $200.00 clothing budget this month: $115.86 left. My rules checked at the Buy click (above
  approval threshold: $84.14 of clothing, over $50.00), so your Buy approved it."
- Step 2: within a second or two of the click, the phone gets the same kind of receipt, although the purchase was
  made on the console page. When the rules allowed the purchase without asking, the last sentence is "My rules
  checked at the Buy click and allowed it."
- One receipt per order: no repeats while you wait.
- Step 3: no receipt.
- Step 4: the bridge prints `Purchase receipts: off`, and the phone gets no receipt.
- A real-store card (T3) never sends a receipt, whether it pays, stops at the payment step or is declined.

**Time:** 3 min. `[ ] pass / [ ] fail / notes:`

## T6. Telegram: `/bench`

**Setup:** T1. Optional: `STEWARD_BENCH_URL` set to the board's public link before starting the bridge.

1. On the phone, open the command menu (the `/` button): `bench` is listed.
2. Send `/bench`.
3. From the second account (T3), send `/bench`.

**Expected:**
- Step 2: "CommerceBench top 5 (dev: 49 tasks, 147 runs per model)", then one line per model, best first, for
  example "1. claude-sonnet-5.5: 97% [92%, 100%], $0.026 per task run, test 89%", then "Full board:" and either
  `STEWARD_BENCH_URL` or `results/shop-v1/leaderboard.html`.
- Without `results/shop-v1/leaderboard.json`, it answers "No CommerceBench results here yet (… is missing)" and
  how to build it.
- Step 3: "This Steward is private." and nothing else.

**Time:** 1 min. `[ ] pass / [ ] fail / notes:`
