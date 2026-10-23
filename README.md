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

Put an Anthropic API key in your environment (`export ANTHROPIC_API_KEY=...`), then:

```bash
uv run steward-run tasks/dev/hotel-nyc-usual.yaml
```

Each run prints PASS/FAIL per task and writes a trace (`*.trace.jsonl`, one span per model
call, tool call, and mandate decision) and an episode summary (`*.episode.json`) to `runs/`.
Options: `--model` (default `claude-sonnet-5-5`), `--effort` (default `medium`),
`--no-fallbacks`.

## Safety

All purchases stay in the sandbox (or Stripe test mode). No real merchant sites or credentials.

## License

MIT
