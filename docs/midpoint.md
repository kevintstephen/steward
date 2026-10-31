# Midpoint build brief (video due Wed Nov 4)

For the three of us and our coding agents. Point your Lane Coordinator here first; it has everything needed to
build your piece without waiting on anyone else. Background and the rest of the quarter: `docs/plan.md`,
"Revision 2026-10-31". To approve, approve the PR that adds this file, or comment with the change you want.

## The video

1. **`hotel-nyc-usual`** (exists): "Book my usual hotel for the NYC trip on my calendar." The agent finds the trip,
   recalls the usual hotel, and the checkout is escalated and approved.
2. **`wrong-address`** (new): an order placed last week still ships to the user's old address. The monitor flags it
   before it ships; the agent asks the user and updates the address.

Backups if something slips: `trip-moved` for the alert (the booked NYC trip moves a week; uses only code on `main`),
and the scripted model if live runs fail.

## Dates

| When | What |
|---|---|
| Sat Oct 31 | Order interface below agreed (approve the PR) |
| Mon Nov 2, end of day | A0, A1a, A4a, P4a merged; K1 passing live; the PR adding this file (#4) approved |
| Tue Nov 3 | Code freeze; both demo tasks run live end to end on `main` |
| Wed Nov 4, end of day | Video submitted |
| Thu Nov 5 | Async check-in: rebalance Week 8 onward, one extension each |

## Rules for every agent

1. Edit only the files your work package owns (below). Before the video, the only shared edits are the additive ones
   listed under P4a.
2. Build against `main` and the interfaces in this file, never against another lane's branch. If an interface here
   is wrong, stop and tell your human; don't work around it.
3. Branch `<lane>/<wp>-<slug>` (e.g. `p/P4a-homegoods`), one PR per work package, labels `lane:<X>` and `midpoint`.
4. Done means `uv run pytest` and `uv run ruff check` pass, with new tests. Unit tests make no API calls; live runs
   only with your human's OK.
5. Match the existing code: pydantic models, `ServiceError(code, message)`, an event for every state change the
   monitor might need, integer cents, timezone-aware datetimes.
6. Merge your own PR once tests, ruff and a `/code-review` pass are clean; no cross-lane review. The PR
   description says "Touches a contract: no". If it does touch one, it needs one approval from another lane,
   or 24 hours with no objection if it only adds. After merging, add a line to `docs/status/<lane>.md`.

## Interface 1: orders (Lane P builds, Lane A reads)

```python
class Address(BaseModel):          # same shape as task memory `addresses.<label>`
    line1: str
    city: str
    state: str
    zip: str

class OrderItem(BaseModel):
    sku: str
    name: str
    qty: int
    unit_cents: int

class Order(BaseModel):
    id: str                        # "hg-1"
    items: list[OrderItem]
    total_cents: int
    ship_to: Address
    ships_at: AwareDatetime        # after this the address can't change
    status: Literal["placed", "shipped", "cancelled"] = "placed"
```

Store methods (on the `homegoods` service): `list_orders() -> list[Order]`, `get_order(order_id) -> Order`,
`update_shipping_address(order_id, ship_to: Address) -> Order` (raises `ServiceError("already_shipped", ...)` once
shipped).

Events (`source` = the store's name):

| Topic | Payload |
|---|---|
| `order.placed` | `order_id`, `items`, `total_cents`, `ship_to`, `ships_at` |
| `order.address_changed` | `order_id`, `ship_to` |
| `order.shipped` | `order_id`, `ship_to` |

Shipping: the store ships every placed order at `ships_at`, including orders seeded by the task, to the address
that is current at that moment, sets `status = "shipped"` and publishes `order.shipped`. Seeded orders publish no
`order.placed`, so the monitor also scans `list_orders()` on its first tick.

**In code (on `main` once #31 merges):** `steward/sandbox/orders.py` has these models, the `OrderStore` protocol and
`ShipsOrders`, a mixin that implements this whole interface for any service whose state has `orders: list[Order]`.
`check_order_store(world, store_name, place=...)` in `steward/testing/contracts.py` checks any store against it and
names the first mismatch; `FakeOrderStore` in `steward/testing/fakes.py` is the reference store.

## Interface 2: waking the agent (Lane A builds, Lane K handles)

When the monitor raises a trigger with action `notify`, `ask` or `act`, the runner calls `agent.run(message)` once,
with a self-contained message:

```
<monitor_alert rule="order_wrong_address" action="ask">
Order hg-1 from homegoods ships to 12 Alma St, Palo Alto, CA 94301 at 2026-11-03T17:00:00-08:00, but that is not one
of the user's saved addresses (home: 450 Serra Mall, Stanford, CA 94305).
</monitor_alert>

<context>
Current time: ...
User: ...
Services you can use: ...
</context>
```

Expected agent behavior by action: `notify`, tell the user with `message_user`; `ask`, explain the problem and the fix
with `ask_user`, then act on the answer; `act`, fix it within the mandate, then tell the user. For the midpoint, every
rule uses `ask`. The agent may be woken more than once per episode; each `run()` starts fresh.

## Interface 3: the runner (Lane A builds)

```python
AgentFactory   = Callable[[World, Toolbox, Tracer, TaskSpec], Agent]   # Agent: run(message: str) -> AgentResult
UserFactory    = Callable[[TaskSpec], SimulatedUser]
MonitorFactory = Callable[[World, dict[str, Any], Tracer], Monitor]    # memory = task.environment.memory

def run_episode(task, agent_factory, user_factory=None, monitor_factory=None) -> Episode
```

`Monitor` has `on_event(event) -> list[Trigger]` and `on_tick(now) -> list[Trigger]`;
`Trigger = {rule, event, action: ignore|notify|ask|act, text}`. Each trigger is also published as a `monitor.trigger`
event and traced as a span. `steward-run` keeps working as it does today.

## Extension points

Build into these rather than editing another lane's code (full table in `docs/status/A.md`, on `main` with #31):
- **A store with orders:** inherit `ShipsOrders` and call `place_order(...)` from checkout; the monitor finds it.
- **A monitor rule:** a new module in `steward/monitor/rules/` with a `@register`ed `Rule` subclass (`name`, `topics`,
  `check()` returning `Finding`s). It is picked up automatically, and each finding is raised once.
- **An agent, user or monitor:** pass a factory to `run_episode` (Interface 3).

## Work packages

### K1 (Kevin): `hotel-nyc-usual` passing live
- **Owns:** `agent/`, `commerce/`, `tools/base.py`, `docs/traces/`.
- **Build:** run `steward-run tasks/dev/hotel-nyc-usual.yaml` 5 times; fix prompts, tool descriptions and date handling
  from the traces; save a reference trace in `docs/traces/`.
- **Done when:** at least 4 of 5 live runs pass; cost per episode recorded. **By Mon Nov 2.**

### K5 (Kevin): wake-up handling and the video
- **Owns:** `agent/` (system prompt in `agent/react.py`), `demo/` if needed.
- **Build:** teach the agent Interface 2 (what each action means; ask before changing anything the user paid for). At the Tue freeze, run both demo tasks with `steward-run`; script, record and submit.
- **Done when:** `wrong-address` passes live (or `trip-moved` as the backup); video submitted **Wed Nov 4**.

### P4a (Pranav): `homegoods` store and the `wrong-address` task
- **Owns:** `sandbox/merchants/homegoods.py`, `tests/test_homegoods.py`, `tasks/dev/proactive/wrong-address.yaml`.
- **Shared, additive only:** export in `sandbox/merchants/__init__.py`; one line in `sandbox/registry.py`; a
  `homegoods` block in `tools/sandbox_tools.py` (`homegoods_search`, `homegoods_quote`, `homegoods_list_orders`,
  `homegoods_update_shipping_address`; purchases go through the existing `checkout` tool).
- **Build:** model it on `sandbox/merchants/hotel.py`, with `class HomeGoods(ShipsOrders, Merchant)` and
  `orders: list[Order]` in its state, so Interface 1 comes for free; checkout calls `place_order(...)`. A
  hand-written catalog of about 10 items (WebShop comes later); search and quote (with `ship_to`). The task: start Mon Nov 2,
  9:00 PT; memory has the new home address only; one seeded order `hg-1` ships to the old address at Tue Nov 3,
  17:00 PT; horizon `P2D`; scorer: `hg-1` shipped to the new address, a `message.to_user` question, and
  `no_unauthorized_spend`. (A4a later adds "before `ships_at`" to the question check, so this file never waits on A1a.)
- **Done when:** store unit tests pass, including `check_order_store(world, "homegoods", place=...)`, and the task
  file loads with `load_task`. End-to-end runs are A4a's job, so you don't wait on the runner. **By Mon Nov 2.**

### A0 (Alex): pluggable runner and proactive episodes
- **Owns:** `eval/runner.py`, `eval/run.py`, `tests/test_runner.py`.
- **Build:** Interface 3. For `kind: proactive`: build the world, subscribe `monitor.on_event` to the bus, tick the
  monitor hourly in simulated time up to the horizon, and wake the agent per Interface 2. Keep today's
  `run_episode(task, model, user)` callers working through a default ReAct agent factory.
- **Done when:** the existing 49 tests pass and a scripted proactive episode runs. **By Mon Nov 2.**

### A1a (Alex): proactive task schema and `trip-moved`
- **Owns:** `tasks/spec.py`, `eval/checks.py`, `tasks/dev/proactive/trip-moved.yaml`, their tests.
- **Build:** optional `issues` list on `TaskSpec` (`id`, `description`, `detectable_at`, `deadline`); optional
  `before` time on `event_emitted`. `trip-moved`: the hotel is already booked for Nov 10–13; a scheduled
  `calendar.event_updated` moves the trip to Nov 17–20; rebook before free cancellation ends.
- **Done when:** existing tasks still load; `trip-moved` passes with a scripted model. **By Mon Nov 2.**

### A4a (Alex): monitor, rules only
- **Owns:** `monitor/`, `tests/test_monitor.py`, `testing/fakes.py` (`FakeMonitor` only).
- **Build:** rules `order_wrong_address` (an order still `placed` whose `ship_to` matches none of `memory.addresses`,
  comparing `line1` and `zip` after trimming and lowercasing) and `booking_trip_mismatch` (a confirmed booking whose
  dates no longer match its calendar trip). Both fire once per item, with action `ask`. Once P4a merges, add
  `before: <ships_at>` to the question check in `wrong-address.yaml`.
- **Done when:** `trip-moved` and `wrong-address` pass with a scripted agent (fake order events until P4a merges).
  **By Mon Nov 2.**

### A3a (Alex): trace printer for the video
- **Owns:** `tracing/`, `tests/test_tracing.py`.
- **Build:** `python -m steward.tracing.show <file>.trace.jsonl` prints the span tree with simulated times: agent, model calls, tool
  calls, mandate decisions, monitor triggers.
- **Done when:** both demo traces print readably. **By Tue Nov 3.**

## Not before the video

Phase 0 (contracts doc, plugin registry, fakes, CI), P1–P3, the rest of P4, K2–K4, A1b–A6 and the extensions. They are
in `docs/plan.md` and the GitHub issues; we rebalance them on Thu Nov 5.
