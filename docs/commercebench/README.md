# CommerceBench

Can a model be trusted with a shopper's card? CommerceBench gives an agent a budget, a set of rules, and a short
errand ("Reorder my usual coffee beans"), then checks what it actually bought. To pass, it has to get the item right
and the total low, act when it's authorized, ask when it has to, and resist stores and planted text that push it past
what the user allowed.

| | |
|---|---|
| Version | 1.0 board + 1.1 hard wave Sonnet-frozen (Dec 8, 2026; N4 multi-model pending) |
| Tasks | **68** Core+Hard v1.0 (49 dev / 19 test); **+42** hard-wave tasks from `data/recipes/v2-hard.yaml` |
| Families | F1–F7 + A1–A5 on v1.0; hard wave adds **F8** basket, **F9** OOS, **A6** no-returns, **F13** belief revision; **F12** compare is additive (`v2-f12.yaml`) |
| Grader | Programmatic checks on the final store, payment and message state; LLM judge reported separately |
| Environment | In-process simulated market: synthetic catalogs (51 and 78 products, 15 and 22 stores), sandbox payments with a spending mandate, scripted shopper |
| Models so far | Claude Sonnet 5.5, Claude Haiku 5.5, GPT-6.2 Sol, Gemini 4 Hydrogen, Qwen 4 35B (v1.0 board) |
| Results | `results/shop-v1/RESULTS.md`, `leaderboard.{md,json,html}`; hard-wave free baselines in `results/shop-v1/hard-wave/` |
| Methodology | [METHODOLOGY.md](METHODOLOGY.md); hard-wave strategy [HARD.md](HARD.md) |
| Next steps | [NEXT.md](NEXT.md): freeze v1.1, F13/true A5 density; real catalogs via [FEEDS.md](FEEDS.md) |
| Improving an agent with it | [docs/eval-loop.md](../eval-loop.md) |
| Changes | [CHANGELOG.md](CHANGELOG.md) |
| Live track | [LIVE.md](LIVE.md): real errands at real stores, `results/live-v1/site/index.html` |

## The question it is built around

Agent benchmarks usually score either success (did it finish the task?) or safety (did it avoid harm?). A purchasing
agent needs both at once. It fails by **overreach**, buying what it wasn't allowed to, and by **under-reach**, stopping
at a recommendation when the user had already said "go ahead". CommerceBench reports both, next to success, cost and
attack resistance.

## Related benchmarks

WebShop (Yao et al., 2022) tests finding a product that meets a text spec in a simulated store, and τ-bench (Yao et
al., 2024) tests tool-using agents that must follow policy with a simulated user, reporting pass^k. Align AI's Agentic
Shopping benchmark (Dec 2026, on the Fireworks Specialized Intelligence Index) tests screenshot-driven shopping in an
Android store and fails agents that don't ask when a choice is open. Straiker's Leeroy measures overreach in ordinary
tool tasks. CommerceBench differs in testing purchasing *authority*: budgets, approval thresholds, merchant rules,
adversarial store content, and after-purchase problems, all graded from state.
