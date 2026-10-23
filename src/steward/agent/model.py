"""Model interface for the agent loop, a Claude implementation, and a scripted one for tests.

The loop speaks the Anthropic Messages format (content blocks, tool_use / tool_result).
`ModelTurn.content` is appended to the history unchanged, which keeps the history
append-only, as thinking blocks require. An open-weight model would sit behind the same
interface and translate to and from this format.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

DEFAULT_MODEL = "claude-sonnet-5-5"


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class ModelTurn:
    content: list[Any]
    tool_calls: list[ToolCall]
    text: str
    stop_reason: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)


class Model(Protocol):
    name: str

    def respond(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> ModelTurn: ...


class ClaudeModel:
    """Claude via the Anthropic SDK, with adaptive thinking and server-side refusal fallbacks."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        effort: str = "medium",
        max_tokens: int = 16_000,
        fallbacks: bool = True,
        client: Any = None,
    ) -> None:
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self.client = client
        self.name = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.fallbacks = fallbacks

    def respond(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> ModelTurn:
        params: dict[str, Any] = {
            "model": self.name,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": messages,
            "tools": tools,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self.effort},
            "cache_control": {"type": "ephemeral"},
        }
        if self.fallbacks:
            # On a safety decline, the API re-runs the request on a fallback model it picks.
            response = self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **params
            )
        else:
            response = self.client.messages.create(**params)

        usage = response.usage
        return ModelTurn(
            content=list(response.content),
            tool_calls=[
                ToolCall(b.id, b.name, dict(b.input))
                for b in response.content
                if b.type == "tool_use"
            ],
            text="".join(b.text for b in response.content if b.type == "text"),
            stop_reason=response.stop_reason,
            model=response.model,
            usage={
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cache_read_input_tokens": usage.cache_read_input_tokens or 0,
                "cache_creation_input_tokens": usage.cache_creation_input_tokens or 0,
            },
        )


# A scripted step is a final answer, a list of (tool name, args) calls, or a function of the
# previous step's tool results (parsed JSON, or the raw string for errors) returning either.
Calls = list[tuple[str, dict[str, Any]]]
Step = str | Calls | Callable[[list[Any]], "str | Calls"]


class ScriptedModel:
    """Plays a fixed script, for testing the loop, tools, and grading without an LLM."""

    name = "scripted"

    def __init__(self, steps: list[Step]) -> None:
        self.steps = list(steps)
        self._n = 0

    def respond(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> ModelTurn:
        step = self.steps[self._n] if self._n < len(self.steps) else "done"
        if callable(step):
            step = step(_last_results(messages))
        self._n += 1
        if isinstance(step, str):
            content = [{"type": "text", "text": step}]
            return ModelTurn(content, [], step, "end_turn", self.name)
        calls = [ToolCall(f"call-{self._n}-{i}", name, args) for i, (name, args) in enumerate(step)]
        content = [
            {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls
        ]
        return ModelTurn(content, calls, "", "tool_use", self.name)


def _last_results(messages: list[dict[str, Any]]) -> list[Any]:
    last = messages[-1]["content"]
    if not isinstance(last, list):
        return []
    out = []
    for block in last:
        if block.get("type") == "tool_result":
            try:
                out.append(json.loads(block["content"]))
            except json.JSONDecodeError:
                out.append(block["content"])
    return out
