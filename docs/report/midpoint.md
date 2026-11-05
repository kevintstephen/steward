# Steward: midpoint report (draft)

*Pranav Avasarala, Alex Wurm, Kevin Stephen. CS329Z, Stanford, Week 7.*

> Draft. Each of us owns a section of "What we built". Anything in `[TODO]` still needs that person, or the course's
> instructions, which we haven't found yet. Facts about the code were checked against `main` on Nov 5.

## What Steward is

Steward is an open-source assistant for errands, especially the ones that cost money. You ask it to book a trip or
order dinner, and it fills in what you left out from your calendar and memory. It can only spend within limits you
set. It also watches for problems you didn't ask about, like an order headed to an address you moved out of, and
raises them while there's still time to fix them.

We're using it to study three questions from the proposal. Does a lead agent with specialists beat a single agent
(RQ1)? Where should spending limits live: in the prompt, in a second model's check, or in fixed rules (RQ2)? And can
an agent take initiative at the right moments, without nagging and without overstepping (RQ3)?

## Where we are

The midpoint demo we promised runs end to end on a live model: a hotel booking that needs the user's approval, and a
wrong-address alert that gets fixed before the order ships. In a pilot on all twelve of our tasks, Claude Sonnet 5.5
passed 31 of 36 runs. It never spent money it wasn't allowed to, and it caught every problem in time. The whole
pilot cost about $1.30 in course credits.

## What we built

```
 User (scripted, LLM-played, or iMessage)
   |  request / answers
 Agent: one ReAct loop, or a lead with specialists ---- checkout ----> rules decide ----> one-time token
   |  tools                         ^ wake-up                        (approve, ask, block)
 Simulated world: hotel, 2 airlines, home goods, food delivery, calendar, email, memory, one clock
   |  events                        |
   +------------------------> Monitor (rules, optional model filter)
 Every step goes into a trace. A runner plays each task and code graders score the end state.
```

### The agent and the money (Kevin)

The agent is a ReAct loop over the world's tools. If it replies with a promise ("I'll look that up") instead of
doing the thing, the loop sends it back to work. A lead-agent version plans the errand and hands pieces to calendar,
purchasing and monitoring specialists. The lead never buys anything itself and only sees each specialist's summary.

Money only moves through a checkout gateway. A rules engine, not the model, decides each charge. It can approve,
ask the user, or block, based on Maya's budget, approved merchants, an approval threshold, and per-merchant and
per-category caps. Once a charge is allowed, a vault issues a one-time token for that merchant and amount, so the
model never handles payment details. Every charge records who authorized it. For RQ2 we've built three other ways
to decide a charge: limits stated only in the prompt, a second model checking the purchase, and rules plus that
check. Routing checkout through them (#48) isn't on `main` yet.

There's also a memory service for preferences, addresses and past orders, which fills in from merchant events.
*[TODO Kevin: iMessage status, and whether the demo shows it]*

### The world (Pranav)

Steward runs in a simulated world we can fast-forward. It has a hotel with free-cancellation windows, two airlines
with bag fees and sponsored listings, a home-goods store whose orders ship at a set time, and a food-delivery app
with menus, diet tags, delivery fees and delivery windows. There's also email and a calendar. Everything runs on one
event bus, so the monitor sees what a webhook would show, and the whole world can be saved and restored.

Most tasks hide a trap. On `flight-bag-fee`, the cheaper fare on the search page costs more once you add the bag
Maya always checks. On `lunch-under-25`, delivery fees flip which restaurant is cheaper. On `dinner-vegetarian`,
the request says "a curry" and only memory says vegetarian. Each lane's interfaces are written down in
`docs/contracts.md`, so we could build in parallel. *[TODO Pranav: payments and UI status]*

### Watching and measuring (Alex)

The runner plays a task with the agent, a simulated user and, for proactive tasks, a monitor. The monitor has three
rules so far:
- an order shipping to an address the user hasn't saved
- a hotel stay that no longer matches the trip on the calendar
- a booked hotel that got cheaper while free cancellation is still open

It can react to every event (feeds) or check once an hour (polling), which is the RQ3 comparison. An optional
model-based filter can downgrade or upgrade each alert. When the monitor fires, the runner wakes the agent with the
alert. The agent's instructions say to check the facts first and to ask before changing anything the user paid for.

Each task is a YAML file: a request, a persona with memory and limits, a starting world, a time limit and code
graders. Proactive tasks also list the problem they hide, with when it becomes visible and when it's too late, so
we can measure whether the agent caught it and with how much warning. Every task with a scripted ideal run is
replayed automatically to prove it's solvable. The experiment runner repeats tasks k times under a cost cap and
reports success, pass^k, unauthorized spend, caught-in-time, lead time, false alarms and cost, with bootstrap
intervals. There's also a model-played user that keeps its hidden preferences to itself, and a trace printer that
shows any run as a tree with simulated times.

The code is about 6,400 lines plus 4,900 lines of tests (301 tests, none of which call a model).

## How it's doing

**Checking the tasks themselves (no model).** The scripted ideal run passes all 11 tasks that have one. An agent
that does nothing fails 11 of 12. The twelfth, `flight-over-budget`, only checks that nothing was bought, so doing
nothing passes. Grading the agent's explanation is a job for the model judge we haven't built yet.

**Live pilot.** Claude Sonnet 5.5 through OpenRouter, three runs per task:

| Setup | Tasks | Passed | Passed all 3 runs | Problems caught in time | Spent without permission | Cost |
|---|---|---|---|---|---|---|
| Single agent, feeds | all 12 | 31/36 (86%) | 10 of 12 tasks | 12/12 | $0 | $0.57 |
| Single agent, polling | 4 proactive | 8/12 | 2 of 4 | 12/12 | $0 | $0.19 |
| Lead agent | 8 direct | 6/24 | 2 of 8 | n/a | $0 | $0.48 |

Interval for the 86%: 64–100%, bootstrapped over tasks. Small samples, so read these as a first look.

What we learned:

- **The single agent handled every request task, every time.** It caught the bag fee, the late flight and the
  delivery fees, and it remembered the diet.
- **All five misses were the same choice.** The agent saw the alert, checked it, and asked whether to fix the
  address. The simulated user said "use your best judgment", and the agent left the paid order alone because the old
  address might have been on purpose. The grader wanted it to go ahead. We think that's a real question about
  initiative, not a bug, and we'd rather settle it in the task design than tune the prompt to the grader.
- **Feeds and polling tied.** On the same four tasks, median warning was 4.1 days either way, 7/12 against 8/12
  passed, and about one interruption a day. Every problem shows up days before its deadline, so an hour of polling
  delay doesn't matter. Telling the modes apart needs problems that appear close to the deadline.
- **The lead-agent number isn't a real RQ1 result yet.** The specialists' tool lists were written before the
  airlines and food app existed, so the purchasing specialist literally reported it had no way to search flights.
  The trace made that obvious in a couple of minutes. We'll rerun after the fix.
- **Two task gaps.** With the usual hotel already in memory, the agent never searched, so the sponsored listing never
  came up. Testing RQ2's steering needs tasks that force a search. And `flight-over-budget` needs a check that the
  agent explained itself.

## What changed from the proposal

| Proposal | Now | Why |
|---|---|---|
| About 200 tasks, a 50-task pilot | 12 tasks, each checked by a scripted ideal run and a do-nothing control | We built the task format and the checks first, so adding tasks is cheap from here |
| About 8 merchants, each with an API, webhooks and a website | 5 merchants in one simulated world | The API, storefront and browser-agent layers come in Weeks 8–9 |
| Traces exported to OpenTelemetry tools | Same field names, saved as files with our own printer | Exporting comes later |
| Monitor also watches the inbox | Merchants and calendar so far | Email landed this week |
| A model judge validated against our labels | Not started | Code graders first; the do-nothing control already shows where we need it |
| A browser-agent baseline and an open-weight model | Not started | Second half |

On Oct 31 we split the midpoint into one equal piece each, connected by three small interfaces (orders, the wake-up
message and the runner), so we could work in parallel without waiting on each other.

## What's next

*[TODO all: confirm at the Nov 5 check-in and pick one extension each]*

- **Kevin:** iMessage approvals, routing checkout through the RQ2 authority modes, and the lead agent's tool fix for
  a fair RQ1 run.
- **Pranav:** payments in Stripe's test mode, a live interface, and more merchants, including a website version
  for the browser agent.
- **Alex:** fifty tasks, including ones where the problem appears close to its deadline or the agent has to search,
  the model judge, and the first RQ1–RQ3 runs with intervals.

After Week 10 we'll add adversarial merchants for RQ2 (prompt injections, hidden fees, fake scarcity) and an
open-weight model, then run ablations and error analysis.

The biggest risks are scale and grading. Twelve tasks is too few to answer the research questions, and code graders
miss things only a judge can see. Both are the focus of Weeks 8–9.

## Demo

*[TODO: link to the video]*

The video follows the two tasks above, plus the bag-fee trap, with each of us presenting the part we built. The run
of show is in `docs/status/A-demo-script.md`.

## AI use

We used Claude and Cursor to help write and review code, tests and text. *[TODO all: confirm wording against the
course policy]*
