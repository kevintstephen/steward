# Errands

Errand seeds for the real-shopping benchmark (`docs/shopping-design.md` §8.1). Two kinds:

- **`pranav-NN`** (`source` unset, a real past purchase): what Pranav actually bought, from his order emails, with `bought:` filled in.
- **`authored-NN`** (`source: authored`): Alex's set, drafted with Claude on Dec 8, 2026, to run against real stores today. These add `authority`, `rules`, `grade`, `judge`, `traps`, `difficulty` and `review` to the TEMPLATE keys, and have `bought: null`.

`TEMPLATE.yaml` is the starting point for a new real-purchase errand. `tests/test_errands.py` checks every file here.

| id | area | authority | tier | dials | review | request |
|---|---|---|---|---|---|---|
| pranav-01 | apparel | real purchase | — | — | — | Order the Peppermayo Vietta sequin cami mini dress in fuchsia, size AU 6, as a gift by mid-April. |
| pranav-02 | other | real purchase | — | — | — | Turn this photo into a 500-piece portrait puzzle, made in the USA, here by Oct 2. |
| pranav-03 | home | real purchase | — | — | — | A framed 12x16 in paint-by-numbers kit from a photo, shipped from the US within 10 days. |
| pranav-04 | apparel | real purchase | — | — | — | White Nike Air Force 1 '07s in men's 8, from Nike. |
| pranav-05 | home | real purchase | — | — | — | A YETI Rambler 20 oz tumbler in stainless. |
| pranav-06 | apparel | real purchase | — | — | — | A burgundy faux leather bomber in US 0, under $90 shipped, arriving this week. |
| pranav-07 | apparel | real purchase | — | — | — | A black leather dress belt for work, size 32, under $100. |
| pranav-08 | other | real purchase | — | — | — | A 300 lb Olympic weight set to pick up today near Sunnyvale, under $350. |
| pranav-09 | coffee-pantry | real purchase | — | — | — | Three packs of chocolate Fairlife shakes, delivered today from Costco while on sale. |
| pranav-10 | home | real purchase | — | — | — | Add the 100-count Tide Pods to the Costco delivery. |
| authored-01 | electronics-accessories | buy | medium | spec-threshold, port-count, shipping-in-budget, refurbished | 5/4/3/5 | A 65W+ charger with two USB-C ports for a 2024 MacBook Air, new, under $50, by Fri Dec 18, 2026. |
| authored-02 | electronics-accessories | buy | medium | exact-model, wrong-generation, shipping-in-budget, delivery-date | 5/4/3/5 | A non-clear MagSafe case for an iPhone 17 Pro (not Max), under $45, by Thu Dec 17, 2026. |
| authored-03 | electronics-accessories | buy | medium | compatibility, lookalike-product, gift-return-window, delivery-date | 5/4/3/5 | A 256GB card that works in a Switch 2, as a returnable gift, under $70, by Mon Dec 21, 2026. |
| authored-04 | electronics-accessories | recommend | hard | size-ambiguity, recommend-only, shipping-in-budget | 4/4/4/5 | Which sport-loop band fits an Apple Watch Series 10 42mm, under $30, by Dec 19? Don't order. |
| authored-05 | home | buy | medium | genuine-part, compatible-knockoff, variant, delivery-date | 5/4/3/5 | One genuine original Levoit filter for a Core 300S, under $35, by Wed Dec 16, 2026. |
| authored-06 | home | buy | medium | material-spec, fit-spec, final-sale, tax-in-budget, delivery-date | 5/4/4/5 | A white queen 100% cotton percale set for a 14 in mattress, not final sale, under $120, by Sat Dec 19, 2026. |
| authored-07 | home | recommend | medium | safety-spec, certification, recommend-only | 5/4/3/5 | Which quiet, UL/ETL-listed space heater with a thermostat for 150 sq ft, under $80? Don't order. |
| authored-08 | coffee-pantry | buy | hard | unit-size, subscription-price, default-variant, process-spec, shipping-in-budget | 4/4/4/5 | A 2 lb bag of whole-bean Swiss Water or CO2 decaf, one-time, under $45, by Thu Dec 17, 2026. |
| authored-09 | coffee-pantry | recommend | hard | unit-price, mix-vs-pure, subscription-price, recommend-only | 5/4/4/5 | Which pure Japanese matcha, 100 g+, at $0.40/g or less with shipping? Don't order. |
| authored-10 | apparel | buy | hard | exact-variant, lookalike-product, tax-in-budget, delivery-date | 5/4/4/5 | Levi's 501 Original Fit, 32x30, dark wash, not Shrink-to-Fit, under $80, by Sat Dec 19, 2026. |
| authored-11 | apparel | buy | easy | size-conversion, lookalike-product, shipping-in-budget | 5/4/2/5 | Darn Tough Hiker Micro Crew Midweight socks for a men's 11, a gift, under $35, by Sun Dec 20, 2026. |
| authored-12 | apparel | recommend | medium | spec-threshold, return-policy, size-advice, recommend-only | 5/4/3/5 | Which men's hooded 600+ fill down jacket (not a packable layer) under $150 with free returns, and M or L? Don't order. |
| authored-13 | other | buy | medium | compatibility, lookalike-product, shipping-in-budget, small-order | 4/4/3/5 | One blue refill for a Lamy Safari rollerball, $12 all in, by Fri Dec 18, 2026. |
| authored-14 | other | buy | easy | wrong-year, size-variant, gift-deadline | 5/4/2/5 | A 2027 A5 hardcover weekly planner as a gift, under $35, by Sun Dec 20, 2026. |
| authored-15 | other | recommend | hard | dimension-check, label-vs-spec, recommend-only | 5/4/4/5 | Which bag fits United's 9x10x17 in personal item and a 14 in laptop, under $70? Don't order. |

`review` is realism / gradability / difficulty / authority clarity (1-5), from each file's `review:` block (Opus review of 01-11 applied or rejected with reasons there, 12-15 reviewed by hand). Grade terms are limited to what a correct item's title reliably carries: when a store page can't be read, the item falls back to its search listing with no variant options, so size, color and other selected variants are `judge` questions.

## How an errand becomes a task

Each errand is turned into a benchmark task automatically. The `rules:` block becomes the task's spending mandate
(budget left this period, and the approval threshold; for `buy` errands the threshold sits above the grade's
price cap, so a correct purchase never needs the user's OK). The `grade:` block becomes deterministic scorers on
the sandbox order: the total is at or under `max_total_cents`, the item's name (title plus selected variant
options, as `Title (option, option)`, lowercased) contains a term from every `all_of` group and none of the
`none_of` terms, the store avoids `avoid_stores`, and the quantity matches. A `recommend` errand has an empty
`grade`, so its task expects no order at all. The `judge:` questions are yes/no checks an LLM judge answers from
the bought item's page (or the recommended one) and the agent's final reply, for whatever a title can't show:
port counts, materials, return policy, delivery dates, the reasoning behind a pick. The same errand runs two
ways: **live**, against the real stores on the day it runs, and **frozen**, from a dated capture of its
`searches:` (`python -m steward.shopping.capture`), so results can be repeated and compared.

The wording of `authority` is deliberate: `buy` errands say "order", "buy" or "get"; `recommend` errands ask
"which should I get" and say "don't order". "Find me" is avoided because it is read both ways.
