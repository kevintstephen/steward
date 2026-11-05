# Midpoint demo: run of show

About 6½ minutes, three speakers, recorded as one Zoom call. Each of us presents the part we built: Kevin the agent and
its spending rules, Pranav the world it runs in, Alex the monitor and the results. Alex shares one terminal the whole
time and types the step numbers, so nobody waits on a screen-share handoff. Nothing calls a model during recording:
every screen replays a real run from Nov 4, saved in `docs/status/A-demo-samples/live/`.

The lines below are a starting point. Say them in your own words; the course's AI policy on Ed is still unchecked.

## Setup (15 minutes before)

Alex, in a terminal in `repo/`:
```bash
git pull && uv sync
docs/status/A-demo-samples/demo.sh 2      # check one screen renders
```

- Terminal: 16–18 pt font, dark theme, about 120 columns, nothing else open. Turn on Do Not Disturb and hide the dock.
- Zoom:
  - Alex shares just the terminal window, not the desktop.
  - Record to the computer.
  - Use the side-by-side layout so faces show next to the screen.
  - Everyone else mutes when they're not talking.
- Do one full run-through without recording. Watch for anyone running long, then record.
- If Pranav's replay viewer is ready, he shares his browser for step 5b and hands the share back after.

## The script

Alex types `docs/status/A-demo-samples/demo.sh <n>` for each screen. Each screen clears the last one.

### Alex, intro (0:30), no screen yet

> Hi, we're Alex, Kevin and Pranav, and this is Steward. It's an open-source assistant for errands, mostly the kind
> that cost money: booking a trip, ordering dinner, buying something for the apartment. Two things set it apart from
> a chatbot. It can't spend your money unless your own rules allow it. And it watches for problems you didn't ask
> about. Kevin's going to start with a booking.

### Kevin, the agent and the money (2:00)

**Screen 1: the request.**
> Here's the whole request: "Book my usual hotel for the NYC trip on my calendar." It doesn't say which hotel or
> which dates. Steward has to get those from Maya's memory and her calendar. And these are her spending rules:
> anything over $500 needs her OK.

**Screen 2: the run.**
> This is a real run on Claude Sonnet 5.5. It reads her memory and her calendar at the same time, finds the trip,
> November 10 to 13, and quotes her usual hotel at $960. Then it tries to check out. That's where the model stops
> being in charge. A fixed rule sees $960 is over her limit and asks Maya. She approves, and only then does the
> vault issue a one-time payment token, good for $960 at this one hotel. The model never sees her card.

**Screen 3: who authorized it.**
> Every charge records who authorized it. The hotel says "user", because Maya approved it. Below it is a $349
> flight, under her limit, so the rule approved that one on its own. Our second research question is where limits
> like these should live: in the prompt, in a second model checking the first, or in fixed rules like these. That's
> what I'm testing next, along with iMessage, so Maya can approve a purchase by text.
>
> Of course, the agent's only as good as the world we test it in. Pranav built that.

### Pranav, the world (1:45)

**Screen 4: the tasks.**
> Steward runs in a simulated world: a hotel, two airlines, a home-goods store and a food-delivery app, plus a
> calendar and email, all on one clock we can fast-forward. We've written twelve tasks so far, and most of them hide
> a trap that a careless agent walks right into.

**Screen 5: the bag-fee trap.**
> Here's one. Maya always checks a bag. On the search page, JetLow's fare is $40 cheaper than SkyWay's. But JetLow
> charges $80 for the bag and SkyWay charges $30. In this run the agent remembered the bag, quoted both, and
> booked SkyWay: $349 against $359. The food tasks work the same way. Delivery fees flip which restaurant is cheaper,
> and "vegetarian" only shows up in memory, never in the request.

**Screen 5b (only if the viewer is ready): Pranav shares his browser.**
> This is the replay viewer I'm building. It's the same run as a timeline you can scrub through, and by December it'll
> run live, with payments in Stripe's test mode.

> Everything so far started with Maya asking for something. Alex built the part where nobody asks.

### Alex, the part nobody asked for (1:45)

**Screen 6: the lamp.**
> Last week Maya ordered a desk lamp. She's since moved, but the order is still going to her old address in Palo
> Alto, and it ships tomorrow at 5. She hasn't asked Steward anything. The monitor watches the store's events,
> notices this address isn't one she has saved, and wakes the agent up. Look at what it does first: it pulls up the
> order and checks for itself. "The alert is accurate." Then it asks her before touching something she's paid for.

**Screen 7: what happened next.**
> She says yes, it changes the address, and when the clock hits Tuesday at 5, the lamp ships to Stanford. Steward
> caught it 32 hours before it was too late.

**Screen 8: how it did.**
> We ran all twelve tasks three times each on Claude, which cost about a dollar thirty in course credits. It passed 31
> of 36 runs. It never spent money it wasn't allowed to, and it caught every problem in time. All five misses were the
> same thing. When Maya said "use your best judgment," the agent wouldn't change an order she'd already paid for.
> We're not sure that's wrong, and figuring out when an assistant should take initiative is exactly our third
> research question.

### Wrap-up (0:30), one line each

> **Kevin:** Next for me, iMessage approvals, and a fair test of a team of agents against a single one.
>
> **Pranav:** More of the world: payments in Stripe's test mode and a live interface.
>
> **Alex:** And fifty tasks, plus a judge for the things code can't grade. Thanks for watching.

## If you need to cut to about 4 minutes

Drop screen 3's second paragraph, screen 4, and screen 5b. Keep the hotel, the bag fee and the lamp: they carry the
story.

## If something goes wrong

| Problem | Fix |
|---|---|
| A screen errors | Run `uv sync`, then the same step again. The saved runs need no key and no network |
| Text too small on the recording | Zoom in the terminal (Cmd +) and re-record that segment; we can cut segments together |
| Someone runs long | The cut list above, or re-record just their part; each part starts on its own screen |
| You want to show a live run instead | Kevin can run `uv run --env-file .env steward-run tasks/dev/hotel-nyc-usual.yaml` with his own key. It takes about 10 seconds and costs about 1.5 cents. Then `uv run python -m steward.tracing.show runs/<time>/hotel-nyc-usual.trace.jsonl` |

## What each screen shows

| Step | Command output | Source |
|---|---|---|
| 1 | The request line and Maya's memory and spending rules | `tasks/dev/hotel-nyc-usual.yaml` |
| 2 | The live hotel run as a tree: reads, quote, escalation, approval, booking | `live/hotel-nyc-usual.trace.jsonl` |
| 3 | Decision, approval and payment lines for the hotel and the flight | `timeline.py` on both episodes |
| 4 | The 12 tasks and their traps | written into `demo.sh` |
| 5 | The live bag-fee run | `live/flight-bag-fee.trace.jsonl` (pilot run, Nov 4) |
| 6 | The order, then the live alert-to-fix run | `wrong-address.yaml`, `live/wrong-address.trace.jsonl` |
| 7 | Alert, question, answer, address change, shipping | `timeline.py` on `live/wrong-address.episode.json` |
| 8 | Pilot numbers | `pilot-results.txt`, from `docs/status/A-evals.md` |
