# Midpoint results

The numbers in the midpoint report (`docs/report/midpoint.md`, "How it's doing") come from the runs in this folder.
Each subfolder has the experiment's `report.md` (readable), `report.json` (every metric), `config.json` (agent, model,
mode) and one `<task>/r<i>.episode.json` per run. An episode file holds the grader's checks, the agent's final reply
and every event in the simulated world, with times.

To reproduce a run, use the command below with a **new** `--out` folder. Pointing `--out` at one of these folders
resumes it from the saved episodes instead of running again.

## Free checks (no model, deterministic)

Rerunning these gives the same numbers exactly.

| Folder | Command | Result |
|---|---|---|
| `free/oracle-feeds` | `uv run python -m steward.eval.experiment tasks --agent oracle --k 1 --monitor feeds --out runs/oracle-feeds` | 11/11 tasks pass (`hotel-nyc-usual` has no scripted ideal run) |
| `free/oracle-polling` | same with `--monitor polling --out runs/oracle-polling` | 11/11 |
| `free/do-nothing` | `uv run python -m steward.eval.experiment tasks --agent none --k 1 --out runs/do-nothing` | 1/12 (`flight-over-budget`, a known grader gap) |

## Live pilot (Claude Sonnet 5.5 through OpenRouter, Nov 4, 2026)

These call a model, so they need a key and cost money. Model output varies between runs, so expect numbers close to
these, not identical.

| Folder | Tasks | Result | Cost |
|---|---|---|---|
| `pilot/single-feeds` | all 12 | 31/36 runs (86%); 10 of 12 tasks pass all 3 | $0.57 |
| `pilot/single-polling` | 4 proactive | 8/12 | $0.19 |
| `pilot/lead-direct` | 8 direct | 6/24 (the specialists lack flight and food tools; see the report) | $0.48 |
| `pilot/demo-tasks-k3` | the 2 demo tasks | 5/6 | $0.06 |

The commands that produced them, one per folder:

```bash
uv run --env-file .env python -m steward.eval.experiment tasks --agent claude --k 3 --monitor feeds --price-in 2 --price-out 10 --price-cache-read 0.2 --price-cache-write 2.5 --cost-cap 0.8 --out runs/single-feeds
```
```bash
uv run --env-file .env python -m steward.eval.experiment tasks/dev/proactive tasks/dev/food/dinner-old-address.yaml --agent claude --k 3 --monitor polling --price-in 2 --price-out 10 --price-cache-read 0.2 --price-cache-write 2.5 --cost-cap 0.3 --out runs/single-polling
```
```bash
uv run --env-file .env python -m steward.eval.experiment tasks/dev/hotel-nyc-usual.yaml tasks/dev/travel tasks/dev/food/dinner-usual.yaml tasks/dev/food/dinner-vegetarian.yaml tasks/dev/food/lunch-under-25.yaml --agent claude --k 3 --orchestration lead --price-in 2 --price-out 10 --price-cache-read 0.2 --price-cache-write 2.5 --cost-cap 0.8 --out runs/lead-direct
```
```bash
uv run --env-file .env python -m steward.eval.experiment tasks/dev/hotel-nyc-usual.yaml tasks/dev/proactive/wrong-address.yaml --agent claude --k 3 --price-in 2 --price-out 10 --price-cache-read 0.2 --price-cache-write 2.5 --cost-cap 1 --out runs/demo-tasks
```

The `--price-*` options are OpenRouter's prices for Claude Sonnet 5.5 in USD per million tokens. They're used for
the cost column and the cost cap. With a direct Anthropic key, pass that model's prices instead.

The saved live runs shown in the demo video (with traces) are in `docs/status/A-demo-samples/live/`.
