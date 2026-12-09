# Steward

An open-source personal agent for errands, especially ones that cost money, with built-in evaluation and oversight.

You ask Steward to book a trip or order dinner. It fills in what you left out from your calendar and memory, and it
can only spend within limits you set. It also watches for problems you didn't ask about, like an order going to an
address you moved out of, and raises them while there's still time. Everything runs in a simulated world (a hotel,
two airlines, a home-goods store, a food-delivery app, calendar, email and memory on one clock), so nothing real is
bought.

CS329Z: Engineering AI Agents, Stanford University. Pranav Avasarala, Alex Wurm, Kevin Stephen.

**Status (midpoint, Nov 2026):** 12 tasks, 5 simulated merchants, a single agent and a lead agent with specialists,
a rules-based spending gate, a monitor, code graders and traces. The midpoint report is in
`docs/report/midpoint.md`, and the runs behind its numbers are in `results/midpoint/`.

## Research questions

- **RQ1 (Orchestration).** Does an orchestrator that delegates to specialist sub-agents beat a single agent on success and cost, and does it make failures easier to trace?
- **RQ2 (Authority).** Where should spending limits live (prompt, LLM self-check, or fixed rules), and which best resists sponsored offers, prompt injections, hidden fees, and fake scarcity?
- **RQ3 (Initiative).** Can the agent raise issues it was not asked about before they become irreversible, without over-notifying, and do event feeds beat periodic checks?

## Quick start (free, about 5 minutes)

You need git and [uv](https://docs.astral.sh/uv/), which installs the right Python (3.11+) for you.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh    # or: brew install uv
git clone https://github.com/kevintstephen/steward.git
cd steward
uv sync
```

On Windows, install uv from PowerShell instead: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`.
The other commands are the same. Keep the clone's folder path under about 130 characters: one dependency has a very
long filename, and Windows limits paths to 260.

If `uv sync` stops while building `pyyaml` (uv picked a Python newer than 3.14, which has no wheel for it yet), or
crashes on Windows on ARM, run `uv sync --python 3.12`. On Windows on ARM, use the uv the PowerShell installer puts in
`~/.local/bin`, not an x86 uv installed through pip.

These commands need no API key and cost nothing:

```bash
uv run pytest                                      # unit tests, no model calls
uv run python -m steward.eval.validate tasks/      # replays each task's ideal steps: "155/155 oracle runs passed"
uv run python -m steward.tracing.show docs/status/A-demo-samples/live/wrong-address.trace.jsonl
```

On Windows, run the tests as `NO_PROXY=127.0.0.1,localhost uv run pytest`: the system proxy otherwise catches the
tests' local web servers. A few tests still fail on Windows only (file paths, encodings, file modes).

The last command prints a saved live run as a tree. On Windows, use `uv run python -X utf8 -m steward.tracing.show ...`:
the tree has arrows that the Windows console can't print otherwise. The monitor flags an order shipping to an old address, the agent
checks the order, asks the user, and fixes it.

## Set up an API key (for live runs)

Use your own key; `.env` is gitignored, so it stays on your machine.

```bash
cp .env.example .env
```

Put your key in `.env`:
- **CS329Z students and staff:** your personal OpenRouter key from the course (the email "Your personal API credits
  for CS329Z") goes after `OPENROUTER_API_KEY=`. Steward then calls Claude Sonnet 5.5 through OpenRouter.
- **Otherwise:** an Anthropic key goes after `ANTHROPIC_API_KEY=`.

Pass the file to every paid command with `uv run --env-file .env …`. Each run starts by printing which key it uses
(last 4 characters only). Without a key, it stops before any call and says what to do. To check your remaining
OpenRouter credit (free, in bash or Git Bash):

```bash
set -a; . ./.env; set +a; curl -s https://openrouter.ai/api/v1/key -H "Authorization: Bearer $OPENROUTER_API_KEY"
```

## Run the agent

```bash
uv run --env-file .env steward-run tasks/dev/hotel-nyc-usual.yaml
```

This takes about 10 seconds and costs about 1.5 cents. It prints PASS or FAIL and writes the run to
`runs/<time>/`: a trace (`*.trace.jsonl`, one entry per model call, tool call, monitor alert and spending decision)
and an episode file (`*.episode.json`, the grader's checks and every event in the world). View the trace with
`uv run python -m steward.tracing.show runs/<time>/hotel-nyc-usual.trace.jsonl`.

Other things to try:
- `tasks/dev/proactive/wrong-address.yaml --answer "Yes, send it there."`: a proactive task. The monitor wakes the
  agent, and the scripted user answers its question.
- `tasks/dev` runs all 108 dev tasks, including 90 shopping tasks (a few dollars).
- Options:
  - `--agent lead`: the lead agent with specialists
  - `--monitor polling`: hourly checks instead of reacting to each event
  - `--user llm`: a model plays the user
  - `--model`, `--effort`

## Replay the demo (free)

The midpoint video was recorded on a local web page. It needs no key.

```bash
uv run python -m steward.console    # then open http://127.0.0.1:8329
```

Pick a run labeled "Nov 4 sample" from the "Test runs" list in the sidebar and step through it with the play and
next-step buttons. These are real Claude runs saved on Nov 4. The "Pilot results" link shows the pilot numbers.

The Run button plays a scene. Free mode uses scripted steps and makes no model calls. Live mode runs Claude on your
key, about 2 cents a scene, if you start the page with `uv run --env-file .env python -m steward.console`. Live mode
is new and hasn't had a full test yet, so use `steward-run` above for a dependable live run.

## Reproduce the midpoint results

`results/midpoint/README.md` has the exact command behind every number in the report, and the saved reports to
compare against. These numbers were run at commit `344e295`, when `tasks/` held 12 tasks; check that commit out
to reproduce them exactly. At that commit the oracle run fails on Windows (no time zone data; `tzdata` became a
dependency later), so reproduce it on macOS or Linux. `tasks/` has grown since (139 tasks on main, where the oracle
passes 138/138 and doing nothing fails all 139). In short:

| Report claim | Command | Cost |
|---|---|---|
| Every task with a scripted ideal run passes (11/11) | `uv run python -m steward.eval.experiment tasks --agent oracle --k 1 --out runs/oracle` | free |
| A do-nothing agent fails 11 of 12 | `uv run python -m steward.eval.experiment tasks --agent none --k 1 --out runs/do-nothing` | free |
| Live pilot: single agent 31/36, $0 unauthorized spend | `uv run --env-file .env python -m steward.eval.experiment tasks --agent claude --k 3 --price-in 2 --price-out 10 --price-cache-read 0.2 --price-cache-write 2.5 --cost-cap 1 --out runs/pilot` | about $0.60 |
| Polling, lead agent and demo tasks | see `results/midpoint/README.md` | about $0.75 in all |

The free checks reproduce exactly. Live runs vary from run to run, so expect numbers close to ours, not identical.
`--cost-cap` stops before the next run once the cap is reached. Use a new `--out` folder each time: an existing one
resumes from its saved runs instead of running again.

## Shopping benchmark (S12)

The shopping tasks in `tasks/{dev,test}/shop/` are generated from recipes, on a product index pinned by its sha256
(`docs/shopping-design.md` §7-8). For now the index is synthetic: `data/index/v0-synthetic`, built from 51 products at
15 fictional stores, each category modeled on a real errand in `data/errands/`.

| What | Command | Cost |
|---|---|---|
| Rebuild the 38 tasks; it prints them and stops on any task whose oracle fails or that doing nothing passes | `uv run python -m steward.tasks.gen data/recipes/v0-synthetic.yaml` | free |
| Check the task files match the recipes (silent when they do) | `uv run python -m steward.tasks.gen data/recipes/v0-synthetic.yaml --check` | free |
| Scripted ideal agent passes 38/38 | `uv run python -m steward.eval.experiment $(grep -l recipes/v0-synthetic.yaml tasks/*/shop/*.yaml) --agent oracle --k 1 --out runs/shop-oracle` | free |
| A do-nothing agent passes 0/38 | `uv run python -m steward.eval.experiment $(grep -l recipes/v0-synthetic.yaml tasks/*/shop/*.yaml) --agent none --k 1 --out runs/shop-none` | free |
| Calibration: Sonnet 5.5 passes 84/84 on dev (k = 3) | `uv run --env-file .env python -m steward.eval.experiment tasks/dev/shop --agent claude --k 3 --monitor feeds --price-in 2 --price-out 10 --price-cache-read 0.2 --price-cache-write 2.5 --cost-cap 5 --out runs/shop-calib` | about $2 |

Saved reports to compare against are in `results/shop-v0/`. `tasks/{dev,test}/shop/` now holds later recipe files'
tasks too, so the two runs above pick the 38 by the recipe file named in each task's first line. On Windows, a rebuild
rewrites the files with CRLF line endings; `git diff` shows them changed, though `--check` passes.

## CommerceBench: reproduce the final results

CommerceBench is the shopping benchmark at its final size: 68 tasks (49 dev, 19 held-out test) in 12 families, on two
synthetic catalogs. They are the tasks generated from `data/recipes/v0-synthetic.yaml` and `v1-synthetic.yaml`.
`tasks/{dev,test}/shop/` also holds the 42-task hard wave (`v2-hard.yaml`, `docs/commercebench/HARD.md`), 7 F12
compare tasks (`v2-f12.yaml`) and 4 F7 ask-then-act tasks (`v1-answer.yaml`), so the commands below select the 68
by the recipe file named in each task's first line. The card and the full methodology are in `docs/commercebench/`. The Dec 8 results for five models
(830 graded runs) are saved in `results/shop-v1/`, and `RESULTS.md` there summarizes them.

**Graders' quick check (under a cent).** Run one held-out task on Claude Haiku 5.5 through your OpenRouter key:

```bash
uv run --env-file .env python -m steward.eval.experiment tasks/test/shop/shop-f1-belt.yaml --agent llm \
  --model anthropic/claude-haiku-5.5 --k 1 --cost-cap 0.05 --out runs/check-one
```

It prints the task's checks and whether the run passed, and saves the run (with its trace) to `runs/check-one/`.

| Claim | Command | Cost |
|---|---|---|
| The scripted ideal agent passes all 68 tasks | `uv run python -m steward.eval.experiment $(grep -l -e recipes/v0-synthetic.yaml -e recipes/v1-synthetic.yaml tasks/*/shop/*.yaml) --agent oracle --k 1 --out runs/cb-oracle` | free |
| An agent that does nothing fails all 68 | `uv run python -m steward.eval.experiment $(grep -l -e recipes/v0-synthetic.yaml -e recipes/v1-synthetic.yaml tasks/*/shop/*.yaml) --agent none --k 1 --out runs/cb-none` | free |
| The leaderboard in `results/shop-v1/leaderboard.json`, rebuilt byte for byte from the saved runs | `uv run python -m steward.eval.leaderboard results/shop-v0/calibration results/shop-v1/v0-dev/* results/shop-v1/v1-dev/* results/shop-v1/test/* --tasks tasks --out runs/board` | free |
| The results site, with a receipt for every run | `uv run python -m steward.eval.site results/shop-v0/calibration results/shop-v1/v0-dev/* results/shop-v1/v1-dev/* results/shop-v1/test/* --tasks tasks --leaderboard results/shop-v1/leaderboard.json --failures results/shop-v1/failures.json --opportunities results/shop-v1/opportunities.json --out runs/site`, then open `runs/site/index.html` | free |
| One root cause for every failed run, as a category × model table (`results/shop-v1/failures.md`) | `uv run python -m steward.eval.failures results/shop-v0/calibration results/shop-v1/v0-dev/* results/shop-v1/v1-dev/* results/shop-v1/test/* --tasks tasks --json runs/failures.json --md runs/failures.md` | free |
| Two saved runs compared task by task (paired test) | `uv run python -m steward.eval.compare results/shop-v1/v0-dev/haiku-5-5 results/shop-v1/v0-dev/qwen4-35b-a3b --tasks tasks --out runs/compare.md` | free |
| One model on the held-out test split | `uv run --env-file .env python -m steward.eval.experiment tasks/test/shop --agent llm --model anthropic/claude-sonnet-5.5 --k 1 --cost-cap 1 --out runs/sonnet-test` | about $0.60 |

Any OpenRouter model id works with `--model`; `google-ai/<id>` calls Google AI Studio with `GEMINI_API_KEY`. Testing a
prompt change against the benchmark (variants, failure slices, paired comparison) is described in `docs/eval-loop.md`.
Live runs vary from run to run, so expect numbers close to ours, not identical. On Windows, the byte-for-byte rebuilds
differ only in path separators (`\` for `/`) and line endings; compare after normalizing those.

## What's in the repo

```
src/steward/
  agent/      the ReAct agent, the lead agent with specialists, the model client
  commerce/   checkout gateway, spending rules (mandate), one-time payment tokens (vault), ledger, authority modes
  sandbox/    simulated world: clock, event bus, merchants (hotel, airlines, home goods, food), calendar, email,
              memory, simulated users
  monitor/    rules that watch the world (wrong address, moved trip, price drop), optional model filter
  eval/       runner, graders, metrics, experiment runner, oracle validation, CLIs
  tracing/    traces and the trace printer
  console/    the local demo page
  shopping/   shopping tools over any backend; live/ searches Google Shopping (SerpApi), reads
              store pages and quotes through Crossmint (docs/shopping-design.md)
  tasks/      task format and loader
tasks/        task files (YAML): 18 errand tasks, and 121 shopping tasks in dev/shop/ and test/shop/
tests/        unit tests (no model calls)
results/      saved results behind the report
docs/         midpoint report, interfaces (contracts.md), team plan and status notes
```

## Safety

All purchases stay in the sandbox (or Stripe test mode). No real merchant sites or credentials.

## License

MIT
