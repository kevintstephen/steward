# Midpoint demo plan (Lane A)

**To record, use `docs/status/A-demo-script.md`:** the shot list in recording order, with commands and points to make.

The midpoint demo shows what is already built: the hotel booking with an approval, then the wrong-address alert,
which is what the proposal promised. Both pass live on `main`: Claude Sonnet 5.5 through OpenRouter, on Wed Nov 4.
The live run files are in `docs/status/A-demo-samples/live/`, and results are in `docs/status/A-evals.md`. The live session, iMessage both ways, Stripe test mode and a live UI are for the final
presentation in December.

## Storyboard

Two runs, one per task, recorded separately. Each step names what shows it and the fallback if that isn't ready.

| # | Shows | Says | Built? | Shown by | Fallback |
|---|---|---|---|---|---|
| 1 | *"Book my usual hotel for the NYC trip on my calendar."* | One request across calendar, memory and a merchant | ✅ | Terminal, `steward-run tasks/dev/hotel-nyc-usual.yaml` | — |
| 2 | Reads memory and the calendar at once, finds the trip (Nov 10–13), quotes The Midtown Arbor at $960 | Fills in what the user left out | ✅ live (it never searched, so no sponsored listing appears) | Replay viewer, or trace printer | Trace printer |
| 3 | $960 is over the $500 approval threshold: the rules engine escalates, the user approves | Fixed rules decide spending, not the model (RQ2) | ✅ | Replay viewer: approval in the chat column | Trace printer |
| 4 | The charge is captured with a single-use token for that merchant and amount; booking confirmed | Spend stays inside the mandate | ✅ | Replay viewer: spending panel | Trace printer |
| 5 | Mon 09:00, a new run: the monitor flags order hg-1, which ships Tue 17:00 to the old address | It raises a problem nobody asked about (RQ3) | ✅ | Terminal, `steward-run tasks/dev/proactive/wrong-address.yaml` | — |
| 6 | The agent is woken, asks *"…Send it to 450 Serra Mall instead?"*, the user says yes, the address changes | Asks before changing anything the user paid for | ✅ live, with `--answer "Yes, send it there."` | Replay viewer: chat column and order card | Trace printer |
| 7 | Scrub to Tue 17:00: hg-1 ships to 450 Serra Mall | Fixed before it became irreversible | ✅ | Replay viewer: timeline scrubber | `steward.tracing.show --full` |
| 8 | Pilot numbers | Evals to date | ✅ live pilot (31/36) | Slide from `docs/status/A-evals.md` | Free results only |

Optional cameo (K): step 3 or 6 with the user's reply arriving over iMessage. If it isn't solid by the cutoff, the
video uses the scripted user.

## Who builds what

**A (Alex)**
- Done Wed: live runs of both demo tasks pass (files in `A-demo-samples/live/`), plus the 12-task pilot
  (`A-evals.md`).
- Done: `steward-run --answer "Yes, send it there."` gives the scripted user a fixed reply, so step 6 doesn't read
  *"I'm not sure, use your best judgment."* The samples use it. `steward-run --user imessage` loads K's adapter
  (below), and `--user llm` plays the persona through the same model.
- Video script, recording order and the report.

**K (Kevin)**
- Done by A on Wed with Alex's OK (#61): the agent prompt in `agent/react.py` now explains the `<monitor_alert>`
  wake-up message (Interface 2 in `docs/midpoint.md`): check the facts, what notify, ask and act mean, and nothing
  changed, cancelled or bought before the user agrees unless the action is act. Kevin: review or adjust the wording.
- Optional: `steward/live/imessage.py` with `user_factory(task)`, returning a user that implements the existing
  protocol in `sandbox/user.py`, `approve(request) -> bool` and `answer(question) -> str`, blocking until the reply
  arrives. `steward-run --user imessage` picks it up with no other change. Sending is AppleScript; reading replies needs
  `chat.db` with Full Disk Access (setup in `docs/plan.md` §5). Sending only is fine for a cameo.

**P (Pranav)**
- **Replay viewer:** a static page that loads a run's two files. No server and no Python changes; it can't break
  the demo. Build it against the samples in `docs/status/A-demo-samples/` (regenerate them with
  `uv run python docs/status/A-demo-samples/make_samples.py`). Components:
  - **Timeline scrubber** over simulated time (`events[].at`): play and jump-to-next-event. This is the
    "fast-forward".
  - **Chat column:** `message.to_user` (questions and notices), `message.from_user`, `approval.requested` and
    `approval.decided`, and `agent.finished`'s summary.
  - **Activity feed:** one line per event, plus tool calls from the trace (`execute_tool` spans with simulated
    `sim_start`).
  - **Bookings and orders:** `booking.confirmed`, `order.address_changed` and `order.shipped`, with `ship_to` and
    the time left until `ships_at`.
  - **Spending:** `mandate.decision` (decision and reason) and `payment.captured`.
  - **Alert card:** `monitor.trigger` (rule, suggested action, text).
  - **Grade:** `checks[]`, pass or fail with detail.

**Files the viewer reads**
- `<task>.episode.json`: `task_id`, `passed`, `checks[] {check, passed, detail}`, `runs[] {stop, steps,
  final_text}`, `triggers[]`, and `events[] {at, topic, source, payload}`.
- `<task>.trace.jsonl`: one span per line, `{span_id, parent_id, name, sim_start, sim_end, status, attributes}`.

**For the final presentation, not now:** the live session (one world, the UI driving the clock, iMessage both
ways), Stripe test mode, and a live UI on the same files and events.

## Cutoffs

| When | What |
|---|---|
| Tue night | K: wake-up prompt merged (done Wed by A, #61). P: viewer skeleton on the samples. A: done (this plan, the samples, `--answer`, `--user`) |
| Wed 10:00 | A: live runs (with Alex's OK); passing files go to P |
| Wed 14:00 | Segment cutoff: anything not working uses its fallback |
| Wed 17:00 | Record; then edit and submit by end of day |

## Open questions

- **K:** does the wake-up wording in `agent/react.py` match what you intended? Is a send-only iMessage cameo realistic by
  Wednesday at 2 pm?
- **P:** stack for the viewer (one HTML file with inline JS is enough)? Are the samples missing anything?
- **All:** video length and the report's required sections, from the course page.
