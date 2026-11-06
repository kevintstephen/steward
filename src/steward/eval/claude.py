"""The Claude model for the CLIs: each person's own course OpenRouter key when one is set.

If `OPENROUTER_API_KEY` is set (the CS329Z course key), Claude is called through OpenRouter's
Anthropic-compatible endpoint with that key, as OpenRouter's model id, without server-side
fallbacks (an Anthropic-only beta). The endpoint is passed explicitly, so an `ANTHROPIC_BASE_URL`
that a coding tool exports doesn't matter. Otherwise `ClaudeModel` uses `ANTHROPIC_API_KEY`. With
neither key set, `claude_model` raises `MissingKeyError` before any call, so the CLIs can say what to do.
"""

from __future__ import annotations

import os

from steward.agent import model as models

OPENROUTER_BASE = "https://openrouter.ai/api"
OPENROUTER_MODEL = "anthropic/claude-sonnet-5.5"
MISSING_KEY = (
    "No API key set. Copy .env.example to .env, put your OPENROUTER_API_KEY (or ANTHROPIC_API_KEY) "
    "in it, and run with `uv run --env-file .env ...`."
)


class MissingKeyError(ValueError):
    pass


def claude_model(
    name: str | None = None,
    effort: str = "medium",
    max_tokens: int = 16_000,
    fallbacks: bool = True,
) -> models.ClaudeModel:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            raise MissingKeyError(MISSING_KEY)
        return models.ClaudeModel(
            name or models.DEFAULT_MODEL, effort=effort, max_tokens=max_tokens, fallbacks=fallbacks
        )
    import anthropic

    return models.ClaudeModel(
        name or OPENROUTER_MODEL,
        effort=effort,
        max_tokens=max_tokens,
        fallbacks=False,
        client=anthropic.Anthropic(base_url=OPENROUTER_BASE, api_key=key),
    )


def describe(model: models.ClaudeModel) -> str:
    """Which endpoint and whose key a run uses: only the key's last 4 characters."""
    key = os.environ.get("OPENROUTER_API_KEY")
    if key:
        return f"Claude via OpenRouter, OPENROUTER_API_KEY ending ...{key[-4:]}, model {model.name}"
    return f"Claude via Anthropic (ANTHROPIC_API_KEY), model {model.name}"
