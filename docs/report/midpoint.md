# Steward: midpoint report (draft)

*Pranav Avasarala, Alex Wurm, Kevin Stephen. CS329Z, Stanford, Week 7.*

> **Draft for the team (Lane A).** Each section names its owner. `[TODO …]` marks facts only that person can
> supply, or live results still to come. Facts about `main` were checked against `6c6c7b1` (Nov 4). Required length and
> sections: *[TODO Alex: from the course page]*. Edit in a PR; build a PDF at the end.

## 1. Summary (Alex)

Steward is an open-source personal agent for everyday errands, especially purchases, that raises problems before
its user notices them. The proposal set three research questions: orchestration (RQ1), spending authority (RQ2)
and initiative (RQ3). At the midpoint the system runs end to end in a simulated world:
- a single agent and a lead agent with specialists
- five merchants across four kinds
- a commerce layer in which fixed rules decide every charge
- a monitor that watches events or polls
- a task format with code graders
- a trace of every step

The midpoint demo the proposal promised, a trip booking with an approval and then a wrong-address alert, runs on
this code, and both demo tasks pass with a live model: Claude Sonnet 5.5 through OpenRouter on the course credits, at
about $0.015 per episode. Live results so far are small (§4).

## 2. What we built

```mermaid
flowchart LR
  U[User: scripted, LLM-simulated, or iMessage] <--> A[Agent: single ReAct, or lead + specialists]
  A -->|tools| S[Sandbox world: simulated clock and event bus]
  S --- M[Merchants: hotel, homegoods, 2 airlines, food delivery]
  S --- C[Calendar, email, memory]
  A -->|checkout| G[Gateway] --> E[Mandate engine: approve / escalate / block] --> V[Vault: single-use token]
  S -->|events| MON[Monitor: rules, optional LLM filter] -->|wake-up| A
  A & G & MON --> T[Trace]
  R[Runner and graders] --> S
```

### 2.1 Agent and spending authority (Kevin)
- **Single agent:** a ReAct loop over the sandbox tools. It catches replies that only promise an action without
  calling a tool and nudges the agent to use one.
- **Lead agent (RQ1):** it plans and delegates to calendar, purchasing and monitoring specialists. Each specialist is
  its own loop with its own tools and step budget. The lead never checks out itself and receives only each
  specialist's status, summary and artifacts.
- **Commerce layer:**
  - a gateway, the only path to a charge
  - a mandate engine of fixed rules: lifetime budget, approved merchants, approval threshold, per-merchant caps and
    per-category budgets
  - a vault that mints a single-use token for one merchant and amount, which the model never sees
  - a ledger of every decision and charge
- **Authority modes (RQ2):** rules, prompt-only, LLM self-check, and rules plus pre-check. All four are built as
  checkout decisions, but routing checkout through them (#48) is not yet on `main`.
- **Memory service:** preferences, addresses and past orders, which fill in from merchant events.
- **In progress:** iMessage as the user channel. *[TODO Kevin: status, what the demo shows]*

### 2.2 Sandbox: merchants and services (Pranav)
- **Merchants:**
  - `hotels-r-us`: hotel, with free-cancellation windows
  - `homegoods`: household goods; orders with shipping addresses that ship at a set time
  - `skyway` and `jetlow`: flights, with bag fees and sponsored listings
  - `quickbite`: food delivery, with restaurant menus, diet tags, delivery fees and delivery windows
- **Services:** an email service (inbox, search, read, send), plus the calendar.
- **How they work:** every merchant is an in-process service on a shared event bus with snapshot and restore. Events
  play the role the proposal gave to webhooks.
- **Interfaces:** each lane's interfaces are written down in `docs/contracts.md`.
- **In progress:** payments integration and the demo UI. *[TODO Pranav: status, what the demo shows]*

### 2.3 Tasks, monitor and evaluation (Alex)
- **Runner:** one episode per task, with the agent, a user and an optional monitor.
  - Proactive episodes step the clock a minute at a time, and the monitor wakes the agent with a
    `<monitor_alert rule action>` message, at most 10 times per episode.
  - A failing monitor rule is logged and skipped instead of ending the episode.
- **Monitor (RQ3):**
  - three rules: order shipping to an address that isn't saved, hotel stay no longer matching the trip on the
    calendar, and price drop on a booked stay while free cancellation is open
  - two modes: *feeds*, which reacts to each event, and *polling*, which checks hourly
  - an optional LLM filter that chooses ignore, notify, ask or act for each finding, for RQ3's rules+LLM condition
- **Tasks:** YAML with a request, persona, environment, stopping rule and scorer. Proactive tasks also list the
  `issues` they hide, each with a detectable-at time and a deadline, which drive the caught-in-time and lead-time
  metrics. An optional `oracle` scripts the ideal steps, and `steward.eval.validate` replays every oracle to prove
  each task can be solved.
- **Graders:** code checks on final state and events: records exist, events emitted before a deadline, one event
  happening before another (for example, asked before changing an order), no unauthorized spend, spend within a
  limit.
- **Simulated users:** a scripted user, and an LLM user that plays the persona's hidden preferences. Its leak guard
  retries a reply that quotes those preferences or mentions its instructions.
- **Metrics and experiments:**
  - success, pass^k, unauthorized spend, caught in time, lead time, false alarms, interruptions per day, steps,
    tokens and cost, with bootstrap confidence intervals
  - k repeats per task, resumable, with a cost cap checked before each episode
  - a do-nothing control agent, and lead vs. single agent
- **Traces:** spans for each model call, tool call, mandate decision and monitor trigger, using the OpenTelemetry
  GenAI attribute names, written as JSONL. A trace printer shows them as a tree with simulated times.

**Size.** About 6,300 lines of source and 4,900 lines of tests; 297 tests, none of which call a model.

## 3. Changes since the proposal (Alex)

| Proposal | Now | Why |
|---|---|---|
| ~200 tasks (50 dev) by the pilot | 12 dev tasks: 1 hotel, 4 flight, 4 food (1 of them proactive), 3 more proactive | We built the task format, graders and validation first so every task is checked. Next: scale out from templates |
| ~8 merchants with an MCP API, webhooks and an HTML storefront | 5 merchants, in-process, on an event bus | Same backends; the MCP and storefront layers and the browser fallback move to Weeks 8–9 |
| Tracing exported over OpenTelemetry | Same attribute names, written to JSONL | Exporter and Phoenix linkage next (A3b) |
| Monitor watches merchants, calendar and inbox | Merchants and calendar; inbox watcher pending | Email landed this week (P1) |
| LLM judge with κ > 0.6 against hand labels | Not started | Code graders first; one task already shows why we need the judge (§4) |
| Baseline browser agent; open-weight model | Not started | Second half |
| Midpoint demo: trip booking with approval, wrong-address alert | Same, plus an optional iMessage cameo and a replay UI | — |

**Process.** On Oct 31 we gave each person one midpoint piece of about the same size, behind three small
interfaces (orders, the wake-up message and the runner), so the pieces could be built in parallel. Lanes merge
their own PRs after tests and review.

## 4. Evaluation to date (Alex)

**Task suite and graders, with no model calls:**

| Run | Success | Caught in time | Median lead | False alarms/ep |
|---|---|---|---|---|
| Oracle (ideal steps), feeds | 11/11 | 4/4 | 4.1 days | 0 |
| Oracle, polling | 11/11 | 4/4 | 4.1 days | 0 |
| Do-nothing control | 1/12 (8%, 95% CI 0–25%) | 0/4 | n/a | 0 |

- **Every task can be solved, and the graders accept a correct run** (`hotel-nyc-usual` has no oracle yet).
- **The graders reject inaction on 11 of 12 tasks.** The exception, `flight-over-budget`, checks only that nothing
  was bought. Whether the agent told the user why is meant for the LLM judge, so a silent agent passes until the
  judge exists. This is the kind of grader gap the control is there to find.
- **Feeds and polling tie on these tasks,** because every issue is visible days before its deadline and hourly
  polling loses under an hour. Testing RQ3 properly needs issues that appear close to their deadline.

**Live pilot** (Claude Sonnet 5.5 through OpenRouter on course credits, k = 3, about $1.30 in all):

| Run | Tasks | Success | pass^3 | Caught in time | Unauthorized spend | Cost |
|---|---|---|---|---|---|---|
| Single agent, event feeds | all 12 | 31/36 (86%, 95% CI 64–100%) | 83% | 12/12 | $0 | $0.57 |
| Single agent, hourly polling | 4 proactive | 8/12 (67%) | 50% | 12/12 | $0 | $0.19 |
| Lead agent with specialists | 8 direct | 6/24 (25%) | 25% | n/a | $0 | $0.48 |

- **The single agent solves every direct task, 3 runs out of 3.** That covers all eight direct tasks across hotel,
  flight and food. Several of them hide a trap: a bag fee that makes the cheaper fare dearer, a flight that lands
  after the meeting, delivery fees that flip which restaurant is cheaper, a diet only memory mentions, a spending
  limit to respect. The agent never spent without authorization.
- **It caught every proactive issue in time, with no false alarms.** All 5 failures are one behavior. Asked whether
  to fix an address on a paid order, the simulated user answered *"use your best judgment"*. The agent declined to
  change the order, because the old address might be deliberate, and explained how to fix it before it ships. That
  follows the rule we gave it: ask before changing anything the user paid for. The grader expected the answer to
  count as consent. Deciding which is right is a real RQ3 question (initiative without overreach). We'll settle it
  in the task design rather than by tuning to the grader.
- **Feeds and polling tie on the same 4 proactive tasks:** median lead time 4.1 days, success 7/12 vs 8/12, and
  1.12 vs 0.96 interruptions per day. In every task the issue is visible days before its deadline, so the mode
  barely matters. Separating the two modes needs issues that appear close to their deadline.
- **The lead-agent result measures a wiring gap, not orchestration.** The specialists' tool lists predate the
  flight and food merchants, so the purchasing specialist couldn't search flights. A fair RQ1 comparison waits on
  that fix. Even the gap is something the traces made obvious within minutes, which is the case the proposal makes
  for tracing.
- **Two other gaps in the tasks.**
  - With the usual hotel in memory, the agent never searched, so the sponsored listing in `hotel-nyc-usual` was
    never shown. RQ2 needs tasks that force a search.
  - A do-nothing agent passes `flight-over-budget`, because explaining the refusal is left to the LLM judge we
    haven't built.

## 5. Demo (Alex)

Two recorded runs, shown through the terminal, a replay viewer and the trace printer (plan in
`docs/status/A-demo.md`):
1. **"Book my usual hotel for the NYC trip on my calendar."** The agent finds the trip dates, recalls the usual
   hotel, skips a cheaper sponsored listing, and quotes $960. The rules engine escalates, the user approves, a
   single-use token pays, and the booking is confirmed.
2. **Wrong address.** At the start of a new episode the monitor flags an order that ships the next day to the
   user's old address. The agent asks, the user confirms, the address is changed, and the order ships to the new
   home.

*[TODO: link to the video]*

## 6. Plan for the second half (all)

*[TODO all: confirm at the Thu Nov 5 check-in, and pick one extension each]*
- **Weeks 8–9:**
  - scale to the 50-task dev pilot, then the test split
  - MCP API and storefronts, and the browser fallback with its baseline agent
  - the LLM judge and the hand labels for it
  - the inbox watcher
  - the first RQ1–RQ3 runs with confidence intervals
- **Week 10 to finals:**
  - adversarial merchants for RQ2: injections, hidden fees, fake scarcity
  - the open-weight model
  - ablations and error analysis
  - the live demo: iMessage both ways, Stripe test mode, a live UI
- **Extensions under discussion:** household scope, knowledge-graph memory, richer commerce, a web UI, data
  hygiene.

## 7. Risks (Alex)

| Risk | Mitigation |
|---|---|
| No live-model results yet | A capped pilot first, then RQ runs in Weeks 8–9 |
| Integration breaks across lanes (one batch of merges this week broke `main`) | Tests and oracle validation on every PR; fix forward the same day |
| 12 tasks are too few for the RQs | Task templates and `validate` make new tasks cheap to check |
| Code graders miss things only a judge can see | The do-nothing control finds them; the judge in Weeks 8–9 |

## AI use

We used Claude (Anthropic) and Cursor to write and review code, tests and text. *[TODO all: confirm wording]*
