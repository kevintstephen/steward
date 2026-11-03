# Midpoint demo plan (draft, Lane A)

The demo the proposal promised, a hotel booking with an approval and then a wrong-address alert, on one live world:
the user talks to Steward over iMessage (K), sees the world and its payments in a UI (P), and the agent, monitor,
tasks and traces are what is already on `main`. **K, P:** build against the four hooks below and correct anything
marked *assumed*. Every step has a fallback that already works, so the video never waits on an integration.

## Storyboard

One world, `tasks/dev/cross/midpoint-demo.yaml` (Lane A; written after you confirm this plan): the calendar's NYC trip,
the hotels, memory with the usual hotel and the new home address, and homegoods order `hg-1` still shipping to the
old address. Simulated start Mon Nov 2, 09:00 PT.

| # | On screen | Says | Hook | Fallback |
|---|---|---|---|---|
| 1 | iMessage: *"Book my usual hotel for the NYC trip on my calendar."* | RQ1: one request, several services | iMessage → `POST /message` | UI chat box, or `steward-run tasks/dev/hotel-nyc-usual.yaml` |
| 2 | UI feed: calendar read, memory read, quote for The Midtown Arbor ($960) | The agent fills in what the user left out | `GET /events` | Trace printer |
| 3 | iMessage: *"Approve $960.00 at hotels-r-us? Reply YES or NO."* → YES | RQ2: the rules engine escalates, not the model | `approval.requested` → outbox; reply → `approve()` | Scripted user approves |
| 4 | UI spending panel: charge captured, authorized by the user; Stripe test-mode payment *(assumed)* | Spending stays inside the mandate | `payment.captured` | Ledger in the trace |
| 5 | UI: **Fast-forward** → clock runs; alert card: *hg-1 ships to 12 Alma St tomorrow 5 pm* | RQ3: it raised a problem nobody asked about | `POST /advance` | `steward-run tasks/dev/proactive/wrong-address.yaml` |
| 6 | iMessage: *"…Send it to 450 Serra Mall instead?"* → YES; UI order card updates | Ask before changing anything paid for | outbox question; reply → `answer()` | Scripted user |
| 7 | Trace tree: request, mandate decision, approval, trigger, wake-up, address change, with simulated times | Every step is auditable | `python -m steward.tracing.show <trace> --full` | Same (works today) |
| 8 | Slide: pilot results | Evals to date | `docs/status/A-evals.md` | Free results only |

## The four hooks

1. **Live session (A builds).** `uv run python -m steward.live.session <task.yaml> --port 8765` holds one world, the
   agent, the rules monitor and a user whose replies arrive over HTTP. Standard library only, localhost only.
   *`live/` is Lane K's in the ownership map; Kevin, OK for A to add `live/session.py`?*

   | Call | Does |
   |---|---|
   | `GET /state` | `{now, services, memory, ledger}` from the world snapshot |
   | `GET /events?after=<seq>` | Events since `seq`: `{seq, at, topic, source, payload}` |
   | `GET /outbox?after=<seq>` | What to send the user: `{seq, kind: question\|notify\|approval\|summary, text}` |
   | `POST /message {text}` | The user's text: the reply if the agent is waiting on a question or approval (YES/NO), otherwise a new request |
   | `POST /advance {by: "PT6H"}` or `{until: "alert"}` | Runs the clock with the monitor on; wakes the agent on an alert |

2. **iMessage (K).** A bridge outside Python's internals: poll `/outbox` and send each item as a text; send every
   incoming text to `/message`. Inside the session the replies feed the existing `SimulatedUser` protocol
   (`approve(request) -> bool`, `answer(question) -> str` in `sandbox/user.py`), so nothing in the agent changes.
   *Assumed:* one phone number, one conversation, replies within a couple of minutes.

3. **UI (P).** Read-only views on `/state` and `/events`, plus two controls: a **Fast-forward** button
   (`/advance`) and a chat box (`/message`), which doubles as the iMessage fallback. Components, in demo order:
   - Clock: simulated time, with Fast-forward and "to next alert"
   - Activity feed: one line per event (`message.to_user` / `message.from_user`, `mandate.decision`,
     `approval.requested` / `approval.decided`, `payment.captured`, `booking.confirmed`, `order.address_changed`,
     `monitor.trigger`)
   - Bookings and orders: hotel stays; homegoods orders with `ship_to` and a countdown to `ships_at`
   - Spending: the mandate (budget, approval threshold), each charge with who authorized it, and the Stripe test id
   - Alert card: rule, suggested action, deadline
   - Optional: a link per step to the trace (the terminal printer is the fallback)

4. **Payments (P).** Stripe **test mode** behind the existing path, with no change to `commerce/`: on
   `payment.captured`, create a test-mode charge for that amount and emit `payment.processor_confirmed {payment_id,
   processor_id}` for the UI. Test key in `.env` only, never a live key. No new dependency: the Stripe REST API
   through `urllib` *(assumed; your call)*.

## Recording and cutoffs

Record segment by segment and edit them together. Each segment uses the integrated version if it works at the
cutoff, otherwise its fallback. Video length and requirements: *to confirm from the course page*.

| When | What |
|---|---|
| Tue night | K, P: confirm or correct the hooks (reply in the team thread, or edit this file in a PR). A: the session API with a fake world, so K and P can build against it tonight |
| Wed 12:00 | First end-to-end run on the demo world |
| Wed 14:00 | Segment cutoff: anything not working uses its fallback |
| Wed 17:00 | Record; then edit, captions, submit by end of day |

## Open questions

- **K:** OK for A to add `live/session.py`? Can the bridge poll a localhost URL, or does it need a callback?
- **P:** UI stack, and is reading `/state` and `/events` enough? Stripe through `urllib`, or a dependency (that's a
  `pyproject.toml` change)?
- **All:** video length and the report's required sections, from the course page.
