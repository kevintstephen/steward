# Steward

An open-source proactive personal agent with built-in evaluation and oversight.

Steward runs everyday errands, especially purchases, and raises problems before its user notices them. It ships with a sandbox of about 200 tasks and a tracing layer that records every step, used to study orchestration, spending authority, and proactivity.

CS329Z: Engineering AI Agents, Stanford University. Pranav Avasarala, Alex Wurm, Kevin Stephen.

## Research questions

- **RQ1 (Orchestration).** Does an orchestrator that delegates to specialist sub-agents beat a single agent on success and cost, and does it make failures easier to trace?
- **RQ2 (Authority).** Where should spending limits live (prompt, LLM self-check, or fixed rules), and which best resists sponsored offers, prompt injections, hidden fees, and fake scarcity?
- **RQ3 (Initiative).** Can the agent raise issues it was not asked about before they become irreversible, without over-notifying, and do event feeds beat periodic checks?

## Layout

```
src/steward/
  agent/      single ReAct loop, and the orchestrator + sub-agents (calendar/email, purchasing, monitoring)
  memory/     preferences, addresses, past orders
  tools/      calendar, email, and messaging tools (synthetic for eval, MCP for the demo)
  commerce/   merchant gateway, credential vault, mandate engine
  monitor/    merchant/calendar/inbox event watching and the ignore/notify/ask/act filter
  tracing/    OpenTelemetry GenAI spans for every model call, tool call, handoff, and mandate decision
  sandbox/    simulated clock, event bus, and snapshot-able world state; then ~8 simulated
              merchants (MCP API + webhooks + HTML storefront) and synthetic calendar, email, messaging
  tasks/      task spec schema (request, environment, stopping criteria, scorer) and loader
  eval/       code graders, LLM judge, metrics (success, pass^k, unauthorized spend, ...)
tasks/        task YAML files; dev/ and test/ splits
tests/        unit tests
```

## Setup

```bash
uv sync
uv run pytest
```

## Running the agent

Use your own key. On CS329Z that's your personal OpenRouter key from the course staff (the email "Your personal
API credits for CS329Z"). Steward reaches Claude through OpenRouter when `OPENROUTER_API_KEY` is set; otherwise it
uses `ANTHROPIC_API_KEY`.

```bash
cp .env.example .env          # then put your key after OPENROUTER_API_KEY= (.env is gitignored)
uv run --env-file .env steward-run tasks/dev/hotel-nyc-usual.yaml
```

Each run starts by printing which key it uses (only the last 4 characters). It prints PASS/FAIL per task and writes
a trace (`*.trace.jsonl`, one span per model call, tool call, monitor alert and mandate decision) and an episode
summary (`*.episode.json`) to `runs/`.

| Command | What it does | Cost |
|---|---|---|
| `uv run pytest` | Unit tests; no model calls | free |
| `uv run python -m steward.eval.validate tasks/` | Plays each task's ideal steps and checks the grader passes them | free |
| `uv run --env-file .env steward-run <task.yaml or dir>` | Runs Claude on tasks; proactive tasks run with the monitor (`--monitor feeds\|polling`) | paid |
| `uv run --env-file .env python -m steward.eval.experiment <tasks> --agent claude --k 3 --cost-cap 1 --price-in 2 --price-out 10 --out runs/<name>` | k repeats with metrics and a report; `--orchestration lead` for the lead agent | paid |
| `uv run python -m steward.tracing.show runs/<time>/<task>.trace.jsonl [--full]` | Prints a trace as a tree with simulated times | free |

Useful `steward-run` options: `--model`, `--effort` (default `medium`), `--agent single|lead`,
`--user scripted|llm|imessage`, and `--answer "…"` (the scripted user's reply to every question). For the midpoint
demo, see `docs/status/A-demo-script.md`.

## Safety

All purchases stay in the sandbox (or Stripe test mode). No real merchant sites or credentials.

## License

MIT
