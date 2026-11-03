# Steward: Build Plan (three parallel lanes)

**Status as of 2026-10-22 (Week 5).** This plan turns the proposal (`docs/proposal.pdf`) and the work so far into a build that **three people, each running their own team of coding agents, can carry out in parallel**:
- **Lane K (Kevin): Agent & Authority**
- **Lane P (Pranav): Sandbox & Web**
- **Lane A (Alex): Monitor, Tasks & Eval**

Each lane has its own human owner, Coordinator agent, builder agents, file ownership, work packages and milestones. Lanes connect only through frozen contracts and a few planned sync points.

Week numbers assume Week 1 began on Mon 2026-09-21. Under that assumption, Week 7 (midpoint demo) is Nov 2–6, Weeks 8–9 are Nov 9–20, Week 10 is Thanksgiving week, Week 11 is Nov 30–Dec 4 and finals are Dec 7–11. Adjust if the course calendar differs.

## Revision 2026-10-31: the midpoint video, one equal piece each (proposed by Lane A)

**Why.** The midpoint is a video due **Wed Nov 4, end of day**, so code freezes **Tue Nov 3**. We won't get much time together before then, and `main` hasn't moved since Oct 22. The original midpoint path chained Phase 0, P1, K3, A4 and A6 across all three lanes, and left work unevenly spread. This revision gives each of us one demo piece of about the same size that can be built and tested alone; the pieces meet at one small interface we agree on now.

| # | Change | Edited |
|---|---|---|
| 1 | **The video shows the proposal's midpoint demo:** the hotel booking with an approval, then a wrong-address alert. Backup if the alert isn't ready by the freeze: `trip-moved` (the booked trip moves; Steward flags the hotel dates before free cancellation ends), which needs only code already on `main`. | §7 K5, P4a, Lane A; §10 |
| 2 | **One piece each.** K: `hotel-nyc-usual` passing live (K1), the agent handling monitor wake-ups (ask before acting), and the video (K5). P: a `homegoods` store with shipping addresses and the `wrong-address` task (P4a). A: the runner (A0), the rules-only monitor (A4a), the proactive task schema and tasks (A1a), and a trace printer for the video (A3a). | §7 |
| 3 | **Three small interfaces, all in `docs/midpoint.md`:** the store's orders (also §3.1, contract 4), the message that wakes the agent, and the runner. Order events with a `ship_to` address in the same shape as memory addresses, plus `list_orders()` and `update_shipping_address()`. The monitor reads the user's address from the task's memory, so K3 is not needed for the video. | §3.1 |
| 4 | **Everything outside the video waits until after Wednesday:** the contracts doc, plugin registry and fakes (Phase 0, now async and split by owner), P1–P3 and the rest of P4, K2–K4, and A1b–A6. Until the plugin registry exists, adding the store means one line in `sandbox/registry.py` and a block in `tools/sandbox_tools.py`, additive only. | §6, §7 |
| 5 | **Rebalance Week 8 onward at a check-in on Thu Nov 5,** including one second-half extension per person (group and household memory, knowledge graph, richer commerce, open-weight tuning). | §7 sync points |
| 6 | **The monitor takes events and ticks:** `on_event(event)` for feeds and `on_tick(now)` for polling, both returning `list[Trigger]`. RQ3 compares exactly these two. | §3.1 contract 8 |
| 7 | **The runner may wake the agent more than once** with a self-contained message; `ReActAgent.run()` already supports this. The pluggable runner moves from K0.4 to Lane A as A0. | §3.1 contract 5, §6 |
| 8 | **Review only where lanes meet.** Each owner merges their own lane's PRs once tests, ruff and `/code-review` pass; no cross-lane review. A contract change needs one approval from another lane, or, if it only adds, merges after 24 hours with no objection; a breaking change still needs all three. Every PR says "Touches a contract: yes/no", and each lane keeps `docs/status/<lane>.md` as a running digest in place of review requests. | §8 rule 1; §10 |
| 9 | **Ship on the fake:** if a piece misses its merge-by date, its consumer uses the backup or the fake, and the integration moves on. Mon/Thu syncs become async check-ins in the team thread, with a call only when someone is blocked. | §7, §8 |

**Dates before the video.** Sat Oct 31: agree on the order interface. Mon Nov 2, end of day: A0, A4a, A1a and P4a merged; K1 passing live. Tue Nov 3: code freeze, and both demo tasks run live end to end. Wed Nov 4: record and submit the video.

**Build brief:** `docs/midpoint.md` has the interfaces, file ownership and done-when for each midpoint work package. Point your agents there first.

---

## 1. Goals (from the proposal)

Steward is an open-source personal agent that runs everyday errands, especially purchases, and raises problems before its user notices them. It ships with a sandbox of about 200 tasks and a tracing layer that records every step.

- **RQ1 (Orchestration):** does a lead agent with specialist sub-agents beat a single agent on success and cost, and make failures easier to trace? *Owned by Lane K.*
- **RQ2 (Authority):** where should spending limits live (prompt, LLM self-check, fixed rules), and which best resists sponsored offers, injections, hidden fees and fake scarcity? *Lane K owns the authority modes; Lane P owns the adversarial merchants.*
- **RQ3 (Initiative):** can the agent raise unasked-about issues before they become irreversible without over-notifying, and do event feeds beat periodic checks? *Owned by Lane A.*

**Success criteria:**
1. Beat the baseline (a browser agent with the profile in its prompt, no commerce layer, no monitor) on success and pass^k, with **zero unauthorized spend**.
2. Beat simple triggers at catching issues without false alarms.
3. Judge agreement κ > 0.6.
4. CIs and error analysis for every RQ.

**Safety:** sandbox only (or Stripe test mode); no real merchant sites or credentials.

---

## 2. Where we are

| Area | Status | Where |
|---|---|---|
| Sandbox core: clock, event bus, world snapshot/restore | Done (merged, PR #1) | `src/steward/sandbox/{clock,events,world}.py` |
| Task format, YAML loader, code grader, 6 check types | Done (merged, PR #1) | `src/steward/tasks/spec.py`, `src/steward/eval/{checks,grader}.py` |
| Hotel merchant, calendar, merchant base class, payment token | Done (merged, PR #2) | `sandbox/merchants/`, `sandbox/services/calendar.py`, `commerce/payment.py` |
| Single-agent loop, Claude model, gateway, vault, tools, scripted user, tracer, runner, `steward-run` | Merged (PR #3), **not yet run live** (K1) | `agent/`, `commerce/{gateway,vault}.py`, `tools/`, `tracing/`, `eval/{runner,run}.py` |
| Phase 0: CI, contracts doc, plugin registry, pluggable runner, fakes | Not started as of 2026-10-31; after the video, async and split by owner (Revision) | — |
| Mandate engine | Done (scaffold) | `commerce/mandate.py` |
| Demo task `hotel-nyc-usual` | Passes with a scripted model | `tasks/dev/hotel-nyc-usual.yaml` |

**Decisions already made**
- Main model: `claude-sonnet-5-5`, adaptive thinking, effort `medium`, prompt caching, server-side refusal fallbacks.
- Our own tool-use loop over a `Model` interface; history is append-only.
- A service has a **kind** (picks the class) and a **name** (how the task refers to it).
- Merchants share one interface: `quote` → `quote_amount` → `checkout(token)`. Only the gateway can pay.
- Live demo channels: **an open-source Gmail connector** for email and **iMessage** for messaging.

**Known gaps**
- No monitor or proactive tasks.
- Mandate spend isn't in the world snapshot.
- The `.venv` is hidden by iCloud on the Desktop, so the CLI needs `PYTHONPATH=src`.
- No CI.
- Three files every lane would need to edit (`tools/sandbox_tools.py`, `eval/runner.py`, `sandbox/registry.py`). Phase 0 fixes this (§6).

---

## 3. Architecture

```
                 ┌──────────────── Simulated user (scripted → LLM persona) ────────────────┐
                 │                       ask_user / approvals / messages                    │
┌────────────────┴──────────────┐                                                          │
│ Agent                [Lane K] │   tools    ┌──────────────┐   ┌───────────────────────┐  │
│  single ReAct loop  (RQ1 A)   │──────────▶ │ Memory  [K]  │   │ Commerce layer   [K]  │  │
│  lead + sub-agents  (RQ1 B)   │            │ prefs, addrs,│   │  gateway → mandate    │  │
│   - calendar/email            │            │ past orders  │   │  engine → (approval)  │──┘
│   - purchasing (only checkout)│            └──────────────┘   │  → vault → merchant   │
│   - monitoring                │──────────────────────────────▶│  API | browser [P]    │
└──────────────┬────────────────┘                                └───────────┬───────────┘
               │ wakes agent                                                 │
┌──────────────┴────────────────┐   events   ┌─────────────────────────────────┴──────────┐
│ Monitor              [Lane A] │◀───────────│ Sandbox world                     [Lane P] │
│  feeds | storefront polling   │            │  ~8 merchants: API + MCP + webhooks + HTML  │
│  filter: rules → LLM          │            │  email, messaging; adversarial modes        │
│  ignore / notify / ask / act  │            │  (clock/bus/world core: frozen contract)    │
└───────────────────────────────┘            └─────────────────────────────────────────────┘
   Tracer (OTel GenAI spans) [A] · Tasks, runner, metrics, judge [A] · Live Gmail/iMessage/Stripe [K]
```

### 3.1 Contracts between lanes (frozen at the Phase 0 kickoff; changing one needs all three humans)
Phase 0 writes these up in `docs/contracts.md`, with a worked example for each.

1. **Service API:** subclass `Service` (`sandbox/world.py`); `kind` + `State`; all mutable data in `self.state`; `ServiceError(code, message)`; `self.emit(topic, **payload)`.
2. **Service plugins (new in Phase 0):** each service module exposes `KIND`, its class and `def tools(service, ctx) -> list[Tool]`. The registry discovers plugins by module, so a new service never edits a shared file.
3. **Merchant:** `Merchant` base; `quote_amount(quote_id)`, `checkout(quote_id, token)`, `_capture` / `_refund`. List price in search, full price in the quote. Optional `adversarial` config block (Lane P defines the knobs).
4. **Events:**
   - `payment.captured` / `payment.refunded`
   - `mandate.decision`, `approval.requested` / `approval.decided`
   - merchant feed: `price.changed`, `inventory.changed`, `order.*`, `delivery.*`, `flight.schedule_changed` (with `source` = the merchant's name)
   - orders (agreed for the midpoint): `order.placed` {order_id, items, total_cents, ship_to, ships_at}, `order.address_changed` {order_id, ship_to}, `order.shipped` {order_id, ship_to}. `ship_to` has the same shape as a memory address ({line1, city, state, zip}). A store with orders also offers `list_orders()` and `update_shipping_address(order_id, ship_to)`; the update fails with `ServiceError("already_shipped", ...)` once the order has shipped.
   - `calendar.*`, `email.received` / `email.sent`
   - `message.to_user` {kind: question|notify|alert, text}, `message.from_user`, `agent.finished`, `monitor.trigger` {rule, event, action}
5. **Agent factory (built by Lane A as A0):** `run_episode(task, agent_factory, user_factory, monitor_factory=None)`. Lane K supplies agents, Lane A the runner, monitor and users, and nobody edits another lane's code. The runner may call the agent's `run(message)` more than once per episode, once per wake-up; each call gets a self-contained message.
6. **`Model` interface:** `respond(system, messages, tools) -> ModelTurn` (`agent/model.py`).
7. **Simulated user:** `approve(request) -> bool`, `answer(question) -> str`.
8. **Monitor:** `Monitor(world, memory, mode)` with `on_event(event) -> list[Trigger]` (feeds: the runner subscribes it to the bus) and `on_tick(now) -> list[Trigger]` (polling); `Trigger` = {rule, event, action: ignore|notify|ask|act, text}.
9. **Task spec:** `TaskSpec`; new fields are additive and optional; Lane A owns the schema.
10. **Trace attributes:** OpenTelemetry GenAI names; Steward-specific attributes use `steward.*`.

**Fakes for unblocking.** `steward/testing/fakes.py` (Phase 0) has a `FakeMerchant`, `FakeEmail`, `FakeMonitor`, `FakeMemory` and a `ScriptedModel`. Every lane builds and tests against the contracts and these fakes, never against another lane's unfinished code.

### 3.2 Steward's own multi-agent design (RQ1, Lane K)
- **Lead agent:** has memory, the user channel and three delegation tools (`delegate_calendar_email`, `delegate_purchasing`, `delegate_monitoring`). Each takes a brief and returns {status, summary, artifacts}. The lead never calls merchants directly.
- **Sub-agents:** each is a `ReActAgent` with its own prompt, a subset of the tools and a step budget. Only the purchasing sub-agent has `checkout`.
- **Tracing:** each delegation is an `invoke_agent <name>` span nested under the lead's tool span.
- **Shared state:** sub-agents share the memory store and the world, not each other's conversations.
- **Models:** each agent can use a different model, so RQ1 measures cost too.
- **Comparison:** both setups run on the same tasks with the same tools.

---

## 4. Components by lane

### Lane K (Kevin): Agent & Authority
| Component | Detail |
|---|---|
| Single ReAct loop (finish) | live runs; API error handling and retries; truncate large tool results; cost per episode; per-agent prompts |
| Memory store | memory service (preferences, addresses, past orders filled in from order and booking events) plus read, write and search tools |
| Vault and mandate engine | token expiry and an audit log; per-category budgets; per-merchant caps; AP2-style intent mandate; running spend in world state |
| Authority modes (RQ2) | gateway `authority`: `prompt`, `self_check`, `rules`, `rules+precheck` |
| Lead agent + sub-agents (RQ1) | §3.2 |
| Open-weight adapter | `OpenAICompatModel` behind `Model` |
| Live demo | open-source Gmail connector → `LiveEmail`; iMessage → `IMessageChannel`; Stripe test mode |

### Lane P (Pranav): Sandbox & Web
| Component | Detail |
|---|---|
| Email + Messaging services | synthetic email (inbox, search, read, send, scripted `email.received`, including phishing and injection mail); `Messaging` thread with an interruption counter. After the video; feeds Lane A's inbox watcher (A4b) |
| Merchants (7 new, 8 total) | `stayfinder` (hotel), `skyway` + `jetlow` (flights, hidden bag fees, schedule changes), `quickbite` (food delivery, delivery windows), `homegoods` + `shopmart` (WebShop-seeded household goods, shipping addresses), `giftly` (deliver-by dates, sell-outs) |
| Adversarial modes | merchant mixin: sponsored ranking, prompt injection in descriptions and reviews, hidden fees, fake scarcity, seller edits after the quote; turned on per task |
| Storefronts + MCP + webhooks | FastAPI + Jinja HTML per merchant; a FastMCP server per merchant; HTTP webhooks in live mode |
| Browser route + baseline | Browser Use route in the gateway for merchants flagged `api: false` (the gateway-side hook is a Lane K contract, the route implementation is Lane P); baseline browser agent |
| Domain seed tasks | 3–5 tasks with oracle trajectories per merchant, in `tasks/dev/<domain>/` |

### Lane A (Alex): Monitor, Tasks & Eval
| Component | Detail |
|---|---|
| Runner + task schema | pluggable `run_episode` (A0, before the video), proactive episode loop (clock ticks, wake the agent on triggers), schema extensions (`proactive`, `adversarial`, `best_acceptable_offer`), `steward-validate` oracle check |
| Monitor (RQ3) | watches (feeds, storefront polling, calendar, inbox), rules filter, then LLM filter, ignore / notify / ask / act, modes `feeds` / `polling` / `rules_only` / `rules+llm` |
| LLM-simulated user | persona with hidden preferences, approval rules, leak guard |
| Eval infrastructure | metrics (success, pass^k, unauthorized spend, over-escalation, money lost, caught in time, false alarms, lead time, interruptions per day, steering, data shared, cost, latency, trace linkage); experiment runner (parallel, k repeats, resume, cost cap); reports with bootstrap CIs |
| Tracing | OTel exporter to Arize Phoenix; trace-linkage metric; failure taxonomy |
| Tasks | cross-domain and proactive tasks, the human validation flow, 200 total (50 dev / 150 test) |
| Judge + labels | judge prompt; a labeling page; 100 hand-labeled trajectories; κ |
| RQ runs | experiment configurations for RQ1–RQ3 (each lane supplies its components; Lane A runs and reports) |

---

## 5. External tools and accounts

| Tool / account | Why | Needed by | Lane | Cost | Setup |
|---|---|---|---|---|---|
| **Anthropic Console** | Claude for agents, LLM user, judge, self-check | **Kickoff** | K sets up, all use | pay-as-you-go | Org at console.anthropic.com; invite Pranav and Alex; **one workspace per lane** (`steward-k`, `steward-p`, `steward-a`) with its own spend limit and API key, so each lane's agents spend only from their own budget. Ask course staff about credits. |
| **GitHub** | code, PRs, CI | Kickoff | K | free | Add collaborators; protect `main` (PR, green CI, 1 approval; 2 approvals if the PR touches `docs/contracts.md` or shared files); enable Actions; labels `lane:K`, `lane:P`, `lane:A`, `contract-change`. |
| **GitHub Actions CI** | ruff + pytest on every PR | Phase 0 | K | free | `.github/workflows/ci.yml`; no API calls in CI. |
| **Open-weight model host** (OpenRouter *or* Together AI; alternative: vLLM on Stanford compute) | the open-weight runs in the ablations | Week 8 | K | ~$50–150 | Account and key in the K workspace's `.env`; pick the strongest open-weight model with tool calling available at Week 8 (Qwen3 and gpt-oss families are current candidates); smoke-test tool calls. |
| **Browser Use** (OSS) + **Playwright Chromium** | browser route and baseline | Week 6 | P | free | `uv add browser-use playwright` and `uv run playwright install chromium`. |
| **WebShop product data** | household catalogs | Week 5–6 | P | free | Download from the princeton-nlp/WebShop repo, check the license, sample about 2k products into `data/webshop/` (keep raw data out of git or use Git LFS). |
| **MCP Python SDK** | merchant MCP servers | Week 6 | P | free | `uv add mcp`. |
| **Arize Phoenix** (OSS, local) | trace viewer | Week 6 | A | free | `uv add --dev arize-phoenix opentelemetry-sdk opentelemetry-exporter-otlp`; `phoenix serve`. |
| **Demo Gmail account + open-source Gmail connector** | live email (and maybe Calendar) | Week 11 | K | free | Dedicated Google account (never a personal inbox). **(a) IMAP/SMTP:** 2-step verification, app password in `.env`, an open-source IMAP/SMTP client or MCP server; no Google Cloud, no Calendar. **(b) Open-source Gmail/Google Workspace MCP server:** needs a free Google Cloud project with an OAuth client (Gmail and Calendar APIs, consent screen in testing mode, demo account as test user, desktop OAuth client). Decide after a 1-hour spike; choose (b) if we want live Calendar. |
| **iMessage** (macOS Messages) | live user channel | Week 11 (Week 7 optional) | K | free | A Mac that stays on during the demo with Messages.app signed in to a **dedicated Apple ID** for Steward. Grant the terminal / Python **Full Disk Access** (read `~/Library/Messages/chat.db`) and **Automation → Messages** (send via AppleScript). Use a separate macOS user so Full Disk Access doesn't expose personal files. Only Apple devices receive it. |
| **Stripe** (test mode only) | a payment in the live demo | Week 11 | K | free | Account in test mode, `sk_test_…` keys only, Stripe CLI for webhooks; never activate live mode. |

**Dependencies by lane** (each lane adds only its own; the Coordinators resolve `uv.lock` conflicts by re-running `uv lock`):
- K: `openai` (open-weight endpoint only), `stripe`, the chosen Gmail connector (`imapclient` or a community MCP server run as a subprocess). iMessage needs only `osascript` and the standard library's `sqlite3`.
- P: `fastapi`, `uvicorn`, `jinja2`, `httpx`, `mcp`, `browser-use`, `playwright`.
- A: `opentelemetry-sdk`, `opentelemetry-exporter-otlp`, `arize-phoenix` (dev), `numpy`, `scipy`, `scikit-learn`, `pandas`.

**API budget (rough).** About $0.10 per Sonnet episode, or about $0.15 with the LLM user and judge.

| Lane | Phase-by-phase spend | Suggested limit |
|---|---|---|
| K | agent iteration, RQ1/RQ2 development | $300 |
| P | baseline and browser-route development, adversarial smoke tests | $150 |
| A | pilot, LLM user, judge, full RQ matrix (~9k episodes, ≈ $900–1,400) | $1,400 |

To control cost: iterate on dev only; run the test split once per final configuration; enforce the runner's cost cap.

---

## 6. Phase 0: kickoff and parallel-readiness (Week 5; about 2–3 days)

This is the only sequential part. Its job is to freeze the contracts and remove the shared files that would otherwise cause conflicts, so the three lanes can then run independently.

**Async kickoff, after the video (Revision 2026-10-31; no meeting needed):**
1. Each person reads this plan and replies in the team thread: agree, or the change they want.
2. Kevin sets up the Anthropic org with per-lane workspaces, GitHub collaborators, labels and branch protection.
3. Each lane documents its own contracts in `docs/contracts.md` in one PR (Lane K: 1, 2, 3, 6 and the event list; Lane A: 5, 7, 8, 9, 10 and the monitor topics; Lane P: 3's adversarial block and the order events). Each PR needs one approval from another lane.
4. Each person installs Claude Code, clones the repo **outside any iCloud-synced folder**, runs `uv sync && uv run pytest`, and sets their lane's API key in `.env`.

**Lane K Phase 0 work packages (Kevin's agents; the other lanes start their spikes in parallel):**
- **K0.1 Land the work.** Merge PR #2; open PR #3 with the single-agent loop.
- **K0.2 CI and dev environment.** GitHub Actions; README setup notes (clone outside iCloud, or set `UV_PROJECT_ENVIRONMENT`).
- **K0.3 Contracts doc.** Lane K's contracts (1, 2, 3, 6 and the event list) in `docs/contracts.md` per §3.1, with examples; the other lanes write theirs (step 3 above).
- **K0.4 Parallel-readiness refactors.**
  - **Plugin registry:** each service module declares `KIND`, its class and `tools()`; `sandbox/registry.py` auto-discovers modules in `sandbox/merchants/` and `sandbox/services/`. Move the hotel, calendar and `homegoods` tools out of `tools/sandbox_tools.py` into their own modules.
  - **Pluggable runner:** moved to Lane A as A0, before the video (Revision 2026-10-31). Lane A owns `eval/runner.py`.
  - **Fakes:** `steward/testing/fakes.py`, added to by each lane for its own contracts (K: `FakeMemory`, `ScriptedModel`; A: `FakeMonitor`; P: `FakeMerchant`, `FakeEmail`).
  - **Done when** adding a merchant or a tool touches no shared file, and all existing tests pass.

**Phase 0 no longer gates the lanes.** It runs after the video (Nov 5–6); until then each lane builds against the code on `main`, and the only shared edits are the additive ones in Revision change 4.

**Lanes P and A during Phase 0** (spikes that touch no shared code):
- P: WebShop download and sampling; a storefront and FastMCP proof of concept on a scratch branch.
- A: Phoenix + OTel proof of concept; metrics functions that work on snapshot JSON only; drafts of task templates.

---

## 7. Lane plans

Work package (WP) ids are prefixed by lane: `K`, `P`, `A`. Each WP is one branch (`<lane>/<wp-id>-<slug>`, e.g. `p/P2-skyway`) and one PR, with tests. **Needs** lists cross-lane dependencies, with the fake that unblocks the lane until the real thing lands.

### Lane K: Agent & Authority (Kevin)
| WP | Week | Work | Done when | Needs (fake until then) |
|---|---|---|---|---|
| K1 | 7, by Mon Nov 2 | **First live runs.** `steward-run` on the demo task 5 times; read the traces; fix tool descriptions, prompts and date handling; save a reference trace in `docs/traces/` | ≥ 4/5 pass live; cost per episode recorded | — |
| K2 | 8 | **Loop hardening.** Retries per API error type; refusal as a stop reason; tool-result truncation; cost tracking in the trace | tests for each | — |
| K3 | 8 | **Memory store** service and tools (plugin) | agent saves a preference and it appears in the snapshot; past orders fill in from events | `FakeMerchant` events |
| K4 | 8 | **Vault and mandate extensions**; running spend in world state | tests; demo still passes | — |
| K5 | 7, video due Wed Nov 4 | **Midpoint video lead.** Agent prompt for monitor wake-ups (ask the user before acting on an alert); run `hotel-nyc-usual` and `wrong-address` (backup: `trip-moved`) with `steward-run`, no `demo/midpoint.py`; script, record and submit the video | both demo tasks pass live at the Tue Nov 3 freeze; video submitted | K1; A0, A1a, A4a; P4a |
| K6 | 8 | **Lead agent + sub-agents (RQ1)** | the lead-agent setup passes the demo task and 10 dev tasks; delegation spans nested correctly | `FakeMonitor` until A4a |
| K7 | 8 | **Open-weight adapter** `OpenAICompatModel` | smoke test passes; pilot rerun on it | open-weight host account |
| K8 | 9 | **Authority modes (RQ2):** prompt / self_check / rules / rules+precheck | each mode tested against a scripted adversarial merchant | P6 adversarial modes (use `FakeMerchant` with an injected description until then) |
| K9 | 10–11 | **Live demo.** Spikes: Gmail connector, iMessage send/read. Then `LiveEmail`, `IMessageChannel` (approvals by text reply), Stripe test payment, rehearsal | a real email to the demo inbox triggers an iMessage alert, and a text approval completes a sandbox purchase | accounts in §5 |
| K10 | 11–finals | RQ1/RQ2 analysis sections of the report | drafts merged | A10 results |

### Lane P: Sandbox & Web (Pranav)
| WP | Week | Work | Done when | Needs (fake until then) |
|---|---|---|---|---|
| P4a | 7, by Mon Nov 2 | **`homegoods` store for the video:** a small hand-written catalog (no WebShop yet); search, quote, checkout; orders with a `ship_to` address that ship at `ships_at`; `list_orders()`, `update_shipping_address()`; the order events in §3.1 (4); its tools in `tools/sandbox_tools.py` and one line in `sandbox/registry.py`; the `wrong-address` task (an existing order still ships to the user's old address) | tests; `wrong-address` passes with a scripted model | — |
| P1 | 8 | **Email + Messaging services** (plugins with tools); feeds Lane A's inbox watcher (A4b) | CRUD and events tested; a scripted email can move a deadline; interruption counter | — |
| P2 | 8 | **Flights:** `skyway`, `jetlow` (hidden bag fees, `flight.schedule_changed`) + 4 seed tasks | tests; seed tasks pass `steward-validate` | A1b validator (write the oracle against the contract until then) |
| P3 | 8 | **Second hotel `stayfinder` + `giftly`** + seed tasks | as above | — |
| P4b | 8 | **WebShop loader, `shopmart`, `quickbite`**, WebShop catalog for `homegoods` (delivery windows, `delivery.*`) + seed tasks | as above | — |
| P5 | 7–8 | **Storefronts + MCP servers + webhooks** for all merchants | each merchant browsable over HTTP and callable over MCP; webhook delivery tested | — |
| P6 | 8 | **Adversarial modes** mixin + task-level configuration + 2 seed tasks per mode | each mode tested; sponsored and injected content visible in search and storefront | — |
| P7 | 8–9 | **Browser route** (gateway hook from the K contract) + **baseline agent** | baseline runs 10 dev tasks end to end; browser-route failures reported separately | P5; K gateway hook (in contracts) |
| P8 | 10–11 | Support the adversarial runs; fix merchant bugs found in error analysis | — | A10 |

### Lane A: Monitor, Tasks & Eval (Alex)
| WP | Week | Work | Done when | Needs (fake until then) |
|---|---|---|---|---|
| A0 | 7, by Mon Nov 2 | **Pluggable runner** (moved from K0.4): `run_episode(task, agent_factory, user_factory, monitor_factory=None)`; proactive episodes (subscribe the monitor to the bus, tick it, advance the clock, wake the agent on a notify, ask or act trigger) | the existing tests pass; a scripted proactive episode runs | #4 approved (it holds contract 5) |
| A1a | 7, by Mon Nov 2 | **Proactive task schema** (optional `issues` list: `id`, `description`, `detectable_at`, `deadline`; optional `before` time on `event_emitted`) + the backup task `trip-moved` | `trip-moved` passes with a scripted model | — |
| A4a | 7, by Mon Nov 2 | **Monitor, rules only:** `on_event` + `on_tick`; rules for an open order shipping to an address that isn't the user's (from task memory) and a booking whose dates no longer match its calendar trip; the four actions | `trip-moved` and `wrong-address` pass with a scripted agent | P4a for `wrong-address` (a fake order event until then) |
| A3a | 7, by Tue Nov 3 | **Trace printer** for the video (`*.trace.jsonl` as a readable tree) | both demo traces print readably | — |
| A1b | 8 | **`steward-validate`** (oracle check) + task templates | all existing tasks validate; the template doc is written | — |
| A2 | 8 | **Eval infrastructure:** metrics (including caught in time, false alarms, lead time), experiment runner (parallel, k, resume, cost cap), report with bootstrap CIs | runs the demo tasks k=3 and produces a report | `ScriptedModel` |
| A3b | 8 | **Tracing:** OTel exporter, Phoenix, trace-linkage metric | the demo trace is visible in Phoenix | — |
| A4b | 8 | **Monitor, more sources:** inbox and merchant-feed watchers; LLM filter | each watcher tested on a proactive task | P1, K3 (fakes until then) |
| A5 | 8 | **LLM-simulated user** with a leak guard | leak check passes on 20 dev tasks | — |
| A6 | 8 | **Pilot:** 50 dev tasks (P's seed tasks plus cross-domain and 10 proactive tasks), single agent, k=3, error analysis → issues filed to lanes K and P | pilot report | P2–P4b seed tasks |
| A7 | 8–9 | **Full task set:** 200 tasks (150 test); agent-drafted, oracle-checked, human-validated (each human validates the tasks for their own lane's domains) | 200 tasks validated | — |
| A8 | 8–9 | **Judge + labeling page + 100 labels** (all three label; about 30 overlap to measure our own agreement) | κ > 0.6 on dev | A6 trajectories |
| A9 | 9 | **RQ3 modes** (feeds / polling / rules_only / rules+llm) | each mode runs on the proactive dev tasks | A4a, A4b |
| A10 | 9–11 | **Run the RQ matrix** (RQ1–RQ3 on dev, then test), produce the results tables | final results with CIs | K6, K7, K8, P6, P7 |
| A11 | 11–finals | **Error analysis** (failure taxonomy from traces), RQ3 and eval sections of the report, final assembly | report draft | — |

### Cross-lane dependencies and sync points
| When | Sync point | Lanes |
|---|---|---|
| Sat Oct 31 | Order interface (§3.1, contract 4) agreed in the team thread | P, A |
| Mon Nov 2, end of day | A0, A1a, A4a and P4a merged; K1 passing live; #4 approved | all |
| Tue Nov 3 | **Code freeze:** both demo tasks run live end to end on `main` | all |
| Wed Nov 4, end of day | **Midpoint video submitted** (K5) | K |
| Thu Nov 5 | Async check-in: rebalance Week 8 onward, one second-half extension per person, Phase 0 paperwork starts | all |
| Week 8, Wed | P1 (email, messaging) and K3 (memory) merged, which unblocks A4b | P, K → A |
| Week 8, Fri | P2–P4b seed tasks merged, which unblocks A6; P6 adversarial modes merged, which unblocks K8 | P → A, K |
| Week 9, Wed | K6, K7, K8 and P7 merged; RQ configurations locked, which unblocks A10 | K, P → A |
| Week 11, Mon | Live demo freeze | K |

**Critical path (Revision 2026-10-31):** order interface → K1, A0 + A1a + A4a, P4a in parallel → freeze → video → P2–P4b → A6 → K6 / K8 / P7 → A10 → A11.

**When a date slips:** the consuming lane uses the backup or the fake, and the integration moves on. For the video, the backup for `wrong-address` is `trip-moved`, and the backup for live runs is the scripted model.

---

## 8. How each lane's agents work

Each human runs the **same agent setup on their own machine**, scoped to their lane.

| Role | Per lane | Responsibilities |
|---|---|---|
| **Lane Coordinator** | 1 long-lived Claude Code session (Opus 5.5) in the lane owner's main checkout | Turns each of the lane's WPs into a brief (template below). Starts builder sessions. Watches the lane's PRs. Keeps `docs/status/<lane>.md` current. Raises contract questions to the human. Never edits another lane's files. |
| **Builders** | 1 session per active WP (at most 3 at a time per lane), each in its own git worktree | Implement the WP inside the lane's files; tests; ruff + pytest green; open a PR labeled `lane:X` that says what changed, how it was tested and any contract questions. |
| **Reviewer** | a `/code-review` pass on every PR | Correctness bugs and contract violations; the builder fixes them before a human looks. |
| **Eval runner** | Lane A only, on request | Runs `steward-validate` and the scripted suite (free); a live sample only with Alex's OK. |
| **Task author** | Lanes A and P | Drafts task YAML plus the oracle; never marks a task validated. |
| **Human** | the lane owner | Merges their own lane's PRs; reviews every `contract-change` PR and any PR touching a shared file; validates tasks for their domains; hand-labels; approves live-run spend. |

### Rules every lane's agents follow
1. **Contracts are frozen.** A change starts as a `contract-change` PR to `docs/contracts.md` only and merges before any code that depends on it. An additive, backward-compatible change merges after one approval from another lane, or after 24 hours with no objection; a breaking change needs all three humans.
2. **Stay in your lane's files** (map below). Shared files are `pyproject.toml`, `uv.lock` and `README.md`; additive edits only, and conflicts resolved by the PR author re-running `uv lock`.
3. **Build against contracts and fakes**, never against another lane's unmerged branch.
4. **One WP, one branch, one PR.** Commit to your own branch; never push to `main`; never merge. Rebase on `main` before asking for review.
5. **Tests define done.** No API calls in unit tests; live runs are opt-in and charged to your lane's workspace.
6. **Code style:** match the existing code (pydantic models, `ServiceError` codes, events for state changes the monitor can see, integer cents, timezone-aware datetimes).
7. **No real credentials or sites.** Secrets in `.env` only; Stripe test keys only; demo accounts only.

### File ownership map
| Lane | Owns |
|---|---|
| **K** | `agent/`, `commerce/`, `sandbox/services/memory.py`, `tools/base.py`, `live/`, `demo/`, `docs/contracts.md` (as editor; changes need all three), `.github/` |
| **P** | `sandbox/merchants/`, `sandbox/services/{email,messaging}.py`, `sandbox/storefront/`, `sandbox/mcp/`, `commerce/browser.py` (implements K's hook), `agent/baseline.py`, `data/`, `tasks/*/{travel,shopping,food,gifts}/` |
| **A** | `monitor/`, `eval/`, `tracing/`, `tasks/spec.py`, `tasks/*/{cross,proactive}/`, `sandbox/user.py` (LLM user), `results/` |
| **Frozen core** (contract) | `sandbox/{world,events,clock,registry}.py`, `testing/fakes.py`: changes only through `contract-change` PRs |

### Cadence
- **Daily, async:** each Coordinator updates `docs/status/<lane>.md` (done, in progress, blocked on another lane), and each human reads the other two.
- **Twice weekly, Mon and Thu:** an async check-in in the team thread against the sync-point table; a call only when someone is blocked.
- **After each merge to `main`:** CI; Lane A's eval runner runs `steward-validate tasks/` nightly on `main` and posts regressions to the owning lane.

### WP brief template (the Lane Coordinator fills one in per WP)
```
<WP id>: <title>   Lane: <K|P|A>   Branch: <lane>/<id>-<slug>
Goal: <one sentence>
Read first: docs/contracts.md, docs/plan.md §<n>, <existing files>
Owns: <paths in this lane>.  Must not edit: anything outside them.
Uses fakes: <which, until which WP merges>
Build: <numbered steps>
Done when: <tests that exist and pass>, ruff clean, /code-review clean, PR open with label lane:<X>.
Out of scope: <list>
```

---

## 9. Risks and mitigations
| Risk | Mitigation |
|---|---|
| Lanes block each other | Contracts and fakes first; P1 and K3 scheduled early; dated sync points; blockers listed in the status files |
| Merge conflicts | Plugin registry and pluggable runner remove the shared files; file ownership map; small PRs; rebase before review |
| Contract drift | Contract changes need all three humans; the frozen core is enforced in review |
| API cost overruns | Per-lane workspaces with limits; iterate on dev; runner cost cap; caching |
| Run-to-run variance | k=3, pass^k, bootstrap CIs, fixed seeds, identical tools across configurations |
| LLM user leaks the answer | Leak guard plus a leak check; the scripted user stays available |
| Tasks that can't be solved | Oracle trajectory required; human validation checklist |
| Schedule slip before the midpoint | One independent piece per person (K1 + K5, P4a, A0 + A1a + A4a); one agreed interface; backups: `trip-moved` for the alert, the scripted model for live runs |
| Browser route is flaky | Only for `api: false` merchants and the baseline; failures reported separately |
| iMessage has no official API | Behind the `Messaging` interface with a console fallback; pin the demo Mac's macOS version; separate macOS user for Full Disk Access |
| Open-source Gmail connector quality varies | 1-hour spike first; IMAP/SMTP fallback needs no third-party server |
| Safety | Sandbox only; Stripe test mode; dedicated demo Google account and Apple ID; no credentials in the model's context or in traces |

---

## 10. How we verify progress
- **Every PR:** CI green; `/code-review` clean; the owning lane's human merges; a contract or shared-file PR needs a second human. Implementing an approved contract is not a contract change. Every PR description says "Touches a contract: yes/no", and the lane adds a line to `docs/status/<lane>.md` when it merges.
- **Nightly on `main`:** `uv run pytest` and `steward-validate tasks/` (all oracles pass).
- **Milestones:**

| Milestone | Check |
|---|---|
| Phase 0 | adding a toy merchant plugin touches no shared file |
| K1 | demo task ≥ 4/5 live |
| A6 | pilot report |
| Week 7 | both demo tasks pass live at the Tue Nov 3 freeze; video submitted Wed Nov 4 |
| Week 9 | κ > 0.6 on dev; every RQ configuration runs on dev |
| Finals | final tables with CIs; live demo rehearsed |
