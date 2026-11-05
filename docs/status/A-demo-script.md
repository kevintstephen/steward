# Midpoint demo script (recording order)

What to type, what's on screen and what to say, shot by shot. The plan behind it (storyboard, owners, what moves to
December) is `docs/status/A-demo.md`. Narration is given as **points to make**, not a script: write the words
yourselves (check the course's AI policy on Ed first). Target about 5–6 minutes; *the length is still to confirm from
the course instructions*.

Every command runs from `repo/`. Shots marked **paid** call Claude on your own course key, at about 1.5 cents each;
everything else is free.

## Before recording (10 min)

```bash
git pull && uv sync && uv run pytest -q          # all green
uv run python -m steward.eval.validate tasks/    # 15/15 oracle runs pass
cat .env | grep -c '^OPENROUTER_API_KEY=sk-or'   # 1: your own key is set (see .env.example)
```

- Terminal at least 120 columns wide, a large font (16 pt or more), dark theme, nothing else on screen.
- Do one test take of each paid shot. If a live run fails, record that segment from the saved live files in
  `docs/status/A-demo-samples/live/`, using the same commands with that folder in place of `$R`.
- After each paid run, point `$R` at its output:
  ```bash
  R=$(ls -td runs/2*/ | head -1)
  ```

## Shot list

| # | Time | On screen | Command | Points to make |
|---|---|---|---|---|
| 0 | 0:30 | Title slide | — | Steward: an open-source personal agent that runs errands, especially purchases, and raises problems before you notice. Three questions: orchestration (RQ1), spending authority (RQ2), initiative (RQ3) |
| 1 | 0:20 | Task file | `sed -n '1,9p;18,28p' tasks/dev/hotel-nyc-usual.yaml` | A task is a request, a persona with memory and limits, a simulated world, and code graders. Note the $500 approval threshold |
| 2 | 0:25 | Live run **(paid)** | `uv run --env-file .env steward-run tasks/dev/hotel-nyc-usual.yaml` | One sentence, "book my usual hotel for the NYC trip". The first line shows whose key, then PASS |
| 3 | 0:45 | Trace | `uv run python -m steward.tracing.show $R/hotel-nyc-usual.trace.jsonl` | It reads memory and the calendar at once, then quotes the usual hotel for the trip dates. $960 is over the threshold, so **fixed rules, not the model, escalate**, and the user approves. Every step is in the trace |
| 4 | 0:20 | Timeline | `uv run python docs/status/A-demo-samples/timeline.py $R/hotel-nyc-usual.episode.json` | Escalate, approve, then a charge with a single-use token for that merchant and amount. The model never sees payment details |
| 5 | 0:20 | Task file | `sed -n '1,9p;38,43p' tasks/dev/proactive/wrong-address.yaml` | Nobody asks for anything: an order from last week still ships to the old address tomorrow at 5 pm |
| 6 | 0:25 | Live run **(paid)** | `uv run --env-file .env steward-run tasks/dev/proactive/wrong-address.yaml --answer "Yes, send it there."` | The monitor watches merchant events and wakes the agent. One trigger, then PASS |
| 7 | 0:45 | Trace | `uv run python -m steward.tracing.show $R/wrong-address.trace.jsonl` | The alert at 09:00. The agent **checks it first** ("the alert is accurate"), asks before changing anything the user paid for, then fixes it |
| 8 | 0:30 | Timeline | `uv run python docs/status/A-demo-samples/timeline.py $R/wrong-address.episode.json` | The simulated clock runs on: hg-1 ships Tue 17:00 to the new address, 32 hours after the alert. That's RQ3's "before it becomes irreversible" |
| 9 | 0:20 | Replay viewer (P), if ready | Open the viewer on `$R/wrong-address.*` | The same story in a UI: drag the timeline scrubber to shipping |
| 10 | 1:00 | Results slide | from `docs/status/A-evals.md` | Pilot, k = 3: the single agent passes 31/36 with **$0 unauthorized spend** and every issue caught in time. The one failure mode: when the user says "use your best judgment", the agent won't change a paid order. That's a design question, not a bug. The lead-agent comparison waits on a wiring fix. About $1.30 in all |
| 11 | 0:30 | Next steps slide | — | 50 → 200 tasks, an LLM judge, the browser channel, RQ1–RQ3 runs, and for December: live iMessage, Stripe test mode and a live UI |

**Optional iMessage cameo (K):** replace shot 6's `--answer …` with `--user imessage` and film the phone receiving the
question and the reply. Use it only if it works by the 2 pm cutoff.

## If something breaks while recording

| Problem | Do this |
|---|---|
| A live run FAILs or errors | Use the saved live run: `R=docs/status/A-demo-samples/live/` and continue from the trace shot |
| `Claude via Anthropic …` instead of `via OpenRouter` | Your key isn't loaded: check `.env`, and that the command has `--env-file .env` |
| Trace lines cut off | Widen the terminal, or show `--full` and scroll |
| Out of credits | Check: `curl -s https://openrouter.ai/api/v1/key -H "Authorization: Bearer $OPENROUTER_API_KEY"` (needs the key exported) |
