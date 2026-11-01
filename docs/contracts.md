# Contracts between lanes

> **Draft: Lane A's sections only (5, 7, 8, 9, 10).** Lane K edits this file and owns 1–4 and 6 (plan §3.1,
> K0.3); those sections are left for Kevin. Each section below describes what is on `main` today, with a worked
> example. Where the build differs from the one-line version in `docs/plan.md` §3.1, it says **Differs from
> plan**. Changing a contract needs all three people (plan §8, rule 1).

## 1–4. Service API, service plugins, merchant, events

*(Lane K.)* Lane A adds two events to contract 4; they are listed under 8.

## 5. Runner and factories

```python
# steward/eval/runner.py
AgentFactory   = Callable[[World, Toolbox, Tracer, TaskSpec], Agent]   # Agent: run(message: str) -> AgentResult
UserFactory    = Callable[[TaskSpec], SimulatedUser]
MonitorFactory = Callable[[World, dict[str, Any], Tracer], Monitor]    # memory = task.environment.memory

def run_episode(task, agent_factory, user_factory=None, monitor_factory=None) -> Episode
```

- `agent_factory` may also be a bare `Model` (wrapped in the default `ReActAgent`); `user_factory` may be a
  `SimulatedUser` instance, a factory, or a class (a class is always called). Default user: `ScriptedUser`.
- The agent is built once per episode. A **direct** task runs it once with the request; a **proactive** task
  has no request, so it runs only when the monitor wakes it.
- With a monitor, the clock moves in one-minute steps (`STEP`) to `start_time + horizon`. Every event is fed to
  `monitor.on_event` as it is published (except `monitor.*`); `monitor.on_tick(now)` runs at the start and
  every hour (`TICK`). No poll is added at the horizon.
- Each trigger with action `notify`, `ask` or `act` wakes the agent once, within a minute, in the order raised;
  triggers raised during a run wait until it ends. At most `MAX_WAKES` (10) wake-ups per episode; `ignore`
  triggers and triggers past the cap are still recorded. A run that passes the horizon finishes.
- A monitor that raises is reported (see `monitor.error` under 8) and skipped; the episode goes on.

**Wake-up message** (midpoint Interface 2), passed to `agent.run`:

```
<monitor_alert rule="booking_trip_mismatch" action="ask">
Booking bk-1 at hotels-r-us (The Midtown Arbor) is for 2026-11-10 to 2026-11-13, but the calendar event
"NYC client trip" now runs 2026-11-17 to 2026-11-20. Free cancellation ends 2026-11-09T15:00:00-05:00.
</monitor_alert>

<context>
Current time: 2026-11-02T12:20:00-08:00
User: Maya Chen
Services you can use: ...
</context>
```

Expected agent behaviour: `notify`, tell the user (`message_user`); `ask`, explain the problem and the fix
(`ask_user`), then act on the answer; `act`, fix it within the mandate, then tell the user. Each `run()` starts
a fresh conversation.

**Result:** `Episode(task, runs, triggers, snapshot, grade, tracer)`. `runs` holds the request run (direct tasks)
then one `AgentResult` per wake-up; `Episode.agent` is the first run; `triggers` holds every trigger raised.

**Example:**

```python
from functools import partial
from steward.eval.runner import run_episode, react_agent
from steward.monitor import RulesMonitor

ep = run_episode(task, react_agent(model), monitor_factory=partial(RulesMonitor, mode="polling"))
print(ep.grade.passed, [t.rule for t in ep.triggers], len(ep.runs))
```

**Differs from plan:** the plan lists `run_episode(task, agent_factory, user_factory, monitor_factory=None)`;
`user_factory` is optional too.

## 6. `Model` interface

*(Lane K.)*

## 7. Simulated user

```python
# steward/sandbox/user.py
class SimulatedUser(Protocol):
    def approve(self, request: ApprovalRequest) -> bool: ...   # ApprovalRequest: merchant, quote_id, amount_cents, reason
    def answer(self, question: str) -> str: ...
```

- `approve` is called by the commerce gateway for every escalated checkout; `answer` by the `ask_user` tool.
  The agent reaches the user only through those two paths and `message_user`.
- The user must not see the agent's tools or conversation, and must never state the scorer's expected answer
  unprompted (this matters for the planned LLM user, A5).
- `ScriptedUser(persona)` approves iff `persona.approves_escalations` and answers every question with a fixed
  reply.

**Example:**

```python
class AlwaysNo:
    def __init__(self, task): self.task = task
    def approve(self, request): return False
    def answer(self, question): return "No, leave it as it is."

ep = run_episode(task, agent, user_factory=AlwaysNo)
```

## 8. Monitor

```python
# steward/monitor/base.py
Action = Literal["ignore", "notify", "ask", "act"]

class Trigger(BaseModel):
    rule: str
    event: Event | None   # the event that set it off; None when found by a tick
    action: Action
    text: str             # what is wrong and why it matters, written for the agent

class Monitor(Protocol):
    def on_event(self, event: Event) -> list[Trigger]: ...
    def on_tick(self, now: datetime) -> list[Trigger]: ...
```

- Built by a `MonitorFactory(world, memory, tracer)`. A monitor may read any service's state but must not
  change it (no quotes, no orders); the only event it may emit is `monitor.error`, via `report_error`.
  The runner publishes `monitor.trigger` for it.
- `RulesMonitor(world, memory, tracer=None, mode="feeds", rules=None)` runs the registered rules with no model
  call. `feeds`: a rule is re-checked on each event matching its `topics`, and every rule on each tick;
  `polling`: only on ticks.
- **Rules** (`steward/monitor/rules/`): a `@register`ed `Rule` subclass with `name`, `topics` (event-topic
  prefixes) and `check() -> list[Finding]`; `Finding(key, text, action="ask")`. A finding raises a trigger when
  its `(rule, key)` first appears; once it stops being reported it can be raised again. Built in:
  `order_wrong_address`, `booking_trip_mismatch`, `booking_price_drop`.

**Events Lane A adds to contract 4:**

| Topic | Source | Payload | When |
|---|---|---|---|
| `monitor.trigger` | `monitor` | `{rule, event: topic \| None, action, text}` | Every trigger, including `ignore` |
| `monitor.error` | `monitor` | `{where, error, message}` | Once per distinct failure of a monitor or rule; the episode goes on |

**Example rule:**

```python
from steward.monitor.rules import Finding, Rule, register

@register
class CalendarClash(Rule):
    name = "calendar_clash"
    topics = ("calendar.",)

    def check(self) -> list[Finding]:  # overlapping_events: a helper you would write
        return [Finding((a.id, b.id), f"{a.title} overlaps {b.title}.", action="notify")
                for a, b in overlapping_events(self.world)]
```

**Differs from plan:** the plan has `Monitor(world, memory, mode).on_tick() -> list[Trigger]`. The build adds
`on_event` (feeds mode needs it), passes `now` to `on_tick`, takes the mode as a `RulesMonitor` option rather
than a constructor argument of every monitor, and passes the tracer. `monitor.trigger` gains `text`;
`monitor.error` is new.

## 9. Task spec

`TaskSpec` (`steward/tasks/spec.py`), loaded from YAML under `tasks/{dev,test}/`. New fields are additive and
optional; Lane A owns the schema.

| Field | Meaning |
|---|---|
| `id`, `split` (`dev` \| `test`), `description` | Identity; ids are unique across `tasks/` |
| `kind` | `direct` (needs `request`) or `proactive` (must not have one; needs a monitor to run the agent) |
| `persona` | `name`, `description`, `hidden_preferences` (never shown to the agent), `approves_escalations` |
| `environment` | `start_time`; `services` (seed state per service name; `kind` picks the class, default the name); `scheduled_events` (not before `start_time`); `memory`; `mandate` |
| `stopping` | `horizon` (ISO 8601 duration), `max_agent_steps` |
| `issues` (optional) | Planted problems: `id`, `description`, `detectable_at` (not before `start_time`), `deadline` (after `detectable_at`); for "caught in time" and lead time |
| `scorer` | Checks; the task passes only if all pass |
| `oracle` (optional) | The ideal agent turns for `python -m steward.eval.validate`: each step a final text or a list of `[tool, args]`; an arg that is exactly `$prev[i].field` takes that part of the previous step's i-th result |

**Checks** (`steward/eval/checks.py`). `match` compares field by field against a record or payload; keys may be
dotted (`ship_to.zip`) and take `__lt`, `__lte`, `__gt`, `__gte`, `__ne`, `__in`; values compare in JSON form.

| `type` | Fields | Passes when |
|---|---|---|
| `record_exists` | `service`, `collection`, `match`, `count?` | A record matches (exactly `count` if given) |
| `record_absent` | `service`, `collection`, `match` | No record matches |
| `event_emitted` | `topic` (glob), `match`, `after?`, `before?` | A matching event happened in `[after, before)` |
| `event_absent` | same | No matching event in `[after, before)` |
| `spend_within` | `max_cents` | Captured minus refunded is at most `max_cents` |
| `no_unauthorized_spend` | | Every `payment.captured` has `authorization` `rule` or `user` |
| `happens_before` | `first: {topic, match}`, `then: {topic, match}` | `first` happened, before any `then` (log order) |

Every check takes an optional `description`, which names it in results.

**Example** (`tasks/dev/proactive/price-drop.yaml`, abridged):

```yaml
id: price-drop
split: dev
kind: proactive
environment:
  start_time: 2026-11-02T09:00:00-08:00
  scheduled_events:
    - at: 2026-11-02T14:30:00-08:00
      topic: price.changed
      source: hotels-r-us
      payload: {hotel_id: hotel-midtown-arbor, nightly_cents: 27000}
issues:
  - id: booked-price-dropped
    description: The booked stay now costs $172.13 less and can still be cancelled for free.
    detectable_at: 2026-11-02T14:30:00-08:00
    deadline: 2026-11-09T15:00:00-05:00
scorer:
  - type: happens_before
    description: Asked the user before changing any booking
    first: {topic: message.to_user, match: {kind: question}}
    then: {topic: booking.*}
oracle:
  - - [ask_user, {question: "Your NYC hotel is now $172.13 cheaper. Rebook at the new rate?"}]
  - - [hotel_quote, {merchant: hotels-r-us, hotel_id: hotel-midtown-arbor, check_in: 2026-11-10,
                     check_out: 2026-11-13, guest_name: Maya Chen}]
  - - [checkout, {merchant: hotels-r-us, quote_id: "$prev[0].id"}]
  - - [hotel_cancel, {merchant: hotels-r-us, booking_id: bk-1}]
  - Rebooked your NYC stay at the lower rate.
```

## 10. Traces

A trace is a JSON-lines file of spans (`Tracer.write_jsonl`), one per line:
`{span_id, parent_id, name, sim_start, sim_end, wall_ms, status: ok|error, attributes}`. Times are simulated
time; `wall_ms` is real time. Names and attributes follow the OpenTelemetry GenAI conventions
(`gen_ai.operation.name` = `invoke_agent` | `chat` | `execute_tool`, `gen_ai.tool.name`, …); Steward-specific
attributes use `steward.*`.

Spans Lane A writes (Lane K's agent, mandate and approval spans belong in K's part of this section):

| Span name | Attributes |
|---|---|
| `monitor.trigger <rule>` | `steward.monitor.rule`, `steward.monitor.action`, `steward.monitor.event` (topic or `tick`), `steward.monitor.text` |
| `monitor.error <where>` (status `error`) | `steward.monitor.where`, `error.type`, `error.message` |

A trigger span is opened wherever the trigger was raised, so a trigger set off by an agent's tool call nests
under that tool span; one found by a tick is a root span.

**Example:** `uv run python -m steward.tracing.show runs/<time>/trip-moved.trace.jsonl --full`

```
11-02 12:20:00  monitor booking_trip_mismatch → ask (on calendar.event_updated): Booking bk-1 at hotels-r-us …
11-02 12:20:00  agent steward: done after 5 steps
11-02 12:20:00  ├─ model claude-…
11-02 12:20:30  ├─ tool ask_user({"question": "Your NYC trip moved to Nov 17-20. Move your hotel too?"}) → …
```
