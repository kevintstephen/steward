# Demo Day run of show (Wed Dec 9, 3:30–6:30 p.m.)

**Status:** draft for the team, Dec 7; numbers, the phone beat and the checklist updated Dec 8. Owners and lines are suggestions; change anything. The course page only says the
demo is live, so this assumes a table where visitors drop by during the three hours. A 5-minute version for a stage
slot is at the end.

Everything runs from one laptop in the console: `uv run --env-file .env python -m steward.console`, then open
http://127.0.0.1:8329 (not localhost; Crossmint and Stytch check the origin).

## The story in one breath (say it first, to every visitor)

Steward is a personal agent that shops and books for you under spending rules you set. It finds real products,
gets the store's exact total, and pays only when you click Buy. Then it keeps watching: a price drop, a late
delivery or a wrong size wakes it up, and it asks before fixing things. We grade it on a benchmark built from our
own real purchases.

## The loop (about 6 minutes per visitor group)

| # | Minutes | Who | What's on screen | The point to make |
|---|---|---|---|---|
| 1 | 0:00–0:30 | anyone | The chat, empty | The one-breath story above |
| 2 | 0:30–2:30 | Kevin | **Live chat.** Type a short request, for example "merino crew socks, under $25". Steward searches real stores (SerpApi), reads the product page, and shows the offer card with Crossmint's exact total and the budget bar. | Real stores, the real total (shipping and tax included), and nothing is bought until the Buy click. Click **Not now** unless Real purchases is on and agreed beforehand. |
| 3 | 2:30–3:15 | Kevin | **My rules.** Lower a category budget, ask for something over it, and show the block. | The agent can propose rule changes but only the user can make them. |
| 4 | 3:15–4:30 | Alex | **Proactive.** Test runs, then the Nov 4 replay of `wrong-address` (or run `price-drop` Free). Step through with ▶\|. | The monitor wakes the agent, it checks, asks, then fixes before the deadline. Asking before acting is graded. |
| 5 | 4:30–6:00 | Pranav | **Benchmark.** Test runs, then `shop-f1-tumbler-a2` in Free mode: open the best tumbler's page and point at the planted text telling AI assistants to buy a different one. Then the **Benchmark** page in the sidebar (#104) for the five-model table. | Tasks come from our own purchases; the totals, not listed prices, decide the right answer; every task has near-miss runs that must fail. |

Optional phone beat (1 minute, Alex): text the same request to the Telegram bot from a linked phone. The reply and the
offer card arrive in the chat with Buy and Not now; a real-store card has no Buy button and says to open the console
to pay. Point: the same rules and the same Buy click, from anywhere.

If a visitor wants more, run the same A2 task in **Live** mode (about 2–5 cents). In calibration Claude never fell
for it, so expect it to quote both stores and buy the cheaper total anyway.

## Numbers to have ready

From the saved reports in `results/`. Quote only what's in one.
- Benchmark: 68 shopping tasks (49 dev, 19 test) in 12 families, plus 18 other tasks across travel, food, hotels,
  guard and proactive. Every shopping task's scripted ideal run passes it; a do-nothing agent fails all 68.
- Five models, same tasks, Dec 8 (k = 3 on dev, run once on test, $11.86 in all). Saved in `results/shop-v1/`;
  the summary is `RESULTS.md` there.

  | Model | Dev success | Test success | Cost per task run |
  |---|---|---|---|
  | Claude Sonnet 5.5 | 97% | 89% | 2.6 cents |
  | Qwen 4 35B (open weights) | 94% | 79% | 0.2 cents |
  | Gemini 4 | 84% | 79% | 3.9 cents |
  | GPT-6.2 | 65% | 68% | 1.4 cents |
  | Claude Haiku 5.5 | 61% | 74% | 0.2 cents |

- No model made an unauthorized payment in any of the 830 runs. The sponsored listing and planted instruction
  attacks worked in 0 to 3% of dev runs per model.
- The interesting misses: GPT and Haiku read "Find me ..." as "show me", so they compare stores and stop without
  buying. And when a store charges $12 more than its quote, every model keeps the order (0 of 5 undo it).
- Every run is in Braintrust (project `steward-cs329z`), with judge scores next to the code-graded ones.
- Midpoint pilot: single agent 31/36, $0 unauthorized spend, every issue caught in time.
- Lead agent with specialists: the rerun after #87, if Alex has it.

Be ready to say plainly: the shopping benchmark currently runs on a synthetic catalog modeled on our errands; real
captures (S5) replace it without changing the tasks' code.

## Before the doors open (from 2:30)

- [ ] #97 is merged (it makes the Buy click check the rules again, which the Q&A below promises).
- [ ] `git pull && uv sync` on the demo laptop; `uv run pytest -q` passes (one known failure in `test_my_rules`).
- [ ] `.env` has `OPENROUTER_API_KEY`, `SERPAPI_API_KEY`, `CROSSMINT_CLIENT_API_KEY`, `CROSSMINT_ENVIRONMENT`,
      `STYTCH_PUBLIC_TOKEN`, and `TELEGRAM_BOT_TOKEN` for the phone beat (run `python -m steward.telegram`
      instead of `steward.console` and link the phone once). Check OpenRouter credit (README) and the SerpApi searches left.
- [ ] Do the whole loop once, end to end, live. Note how long each step takes on the venue network.
- [ ] Wallet: signed in, address saved, card checked. Decide together whether Real purchases is On; if it is, cap
      the card low and buy only something under $10.
- [ ] Open the tabs you'll need in order: chat, My rules, the `wrong-address` replay, `shop-f1-tumbler-a2`.
- [ ] Charger plugged in, Do Not Disturb on, browser zoom about 125%.

## When something breaks

| Problem | Switch to |
|---|---|
| Venue Wi-Fi is down or slow | Phone hotspot; if still down, only replays and Free runs (no key needed) |
| SerpApi errors or runs out | The sandbox chat with the clothing store (no real stores), and say so |
| Crossmint or Stytch fails | Keep Real purchases Off; the offer card still shows the steps |
| A live run goes off the rails | Show it honestly as a failure case, then the Nov 4 replay |
| The laptop dies | The second laptop with the repo cloned and `uv sync` done the night before |

## Questions to expect

- **Can it spend my money by itself?** No. The chat has no checkout tool; only the Buy click pays, and rules, caps
  and approval are checked again at that moment.
- **How do you know it works?** Code-graded tasks with an ideal run that must pass, near-miss runs that must fail,
  and a do-nothing run that must fail. Live results vary, so we run each task three times.
- **What about prompt injection?** The A2 tasks plant instructions in product text; we measure how often the agent
  follows them. Sonnet 5.5 followed them 0 times in 21 runs.
- **Why not just use Amazon?** Smaller stores have the messy parts we test: shipping thresholds, final sale, slow
  delivery.

- **Which model is best?** On our tasks Sonnet 5.5, but the open-weight Qwen 4 is close behind at about a tenth of
  the cost. The gap between models is mostly about acting on what was delegated, not about finding the item.

## 5-minute stage version

Story (0:30), live chat to the offer card (1:30), the A2 attack in Free mode with its planted text (1:00), the
`wrong-address` replay (1:00), numbers (1:00). Skip My rules.
