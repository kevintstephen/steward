"""The Claude model for the CLIs: each person's own course OpenRouter key when one is set.

If `OPENROUTER_API_KEY` is set (the CS329Z course key), Claude is called through OpenRouter's
Anthropic-compatible endpoint with that key, as OpenRouter's model id, without server-side
fallbacks (an Anthropic-only beta). The endpoint is passed explicitly, so an `ANTHROPIC_BASE_URL`
that a coding tool exports doesn't matter. Otherwise `ClaudeModel` uses `ANTHROPIC_API_KEY`. With
neither key set, `claude_model` raises `MissingKeyError` before any call, so the CLIs can say what to do.

`make_model` is for the benchmark, which compares models: it takes an explicit model id. Claude
ids (`anthropic/...` or a bare `claude-...`) take the path above, under the id form that key's
endpoint uses; any other OpenRouter id (`openai/...`, `google/...`) goes to `OpenAICompatModel`
with `OPENROUTER_API_KEY`; a `google-ai/<id>` goes to Google AI Studio's OpenAI-compatible endpoint
with `GEMINI_API_KEY`, as `<id>`. Either way the model is wrapped in a `BudgetedModel`, so every call is
written to the paid-run ledger and the `STEWARD_LIVE_DAILY_USD` cap applies.
"""

from __future__ import annotations

import os
import re

from steward.agent import model as models
from steward.eval.budget import BudgetedModel, RunLedger, daily_cap, ledger_at
from steward.eval.metrics import Prices
from steward.eval.openai_compat import (
    DEFAULT_BASE_URL,
    GOOGLE_AI,
    GOOGLE_AI_BASE_URL,
    OPENROUTER,
    OpenAICompatModel,
)

OPENROUTER_BASE = "https://openrouter.ai/api"
OPENROUTER_MODEL = "anthropic/claude-sonnet-5.5"
MISSING_KEY = (
    "No API key set. Copy .env.example to .env, put your OPENROUTER_API_KEY (or ANTHROPIC_API_KEY) "
    "in it, and run with `uv run --env-file .env ...`."
)


NO_OPENROUTER_KEY = (
    "{model} is called through OpenRouter, so it needs OPENROUTER_API_KEY. Put it in .env "
    "(see .env.example) and run with `uv run --env-file .env ...`."
)
NO_GEMINI_KEY = (
    "{model} is called through Google AI Studio, so it needs GEMINI_API_KEY. Put it in .env "
    "and run with `uv run --env-file .env ...`."
)
DEFAULT_MODEL_ID = OPENROUTER_MODEL
GOOGLE_AI_PREFIX = GOOGLE_AI + "/"
# A bare Claude id with a dashed version, e.g. claude-sonnet-5-5 (OpenRouter: claude-sonnet-5.5).
_BARE_CLAUDE = re.compile(r"(claude-[a-z]+)-(\d+)-(\d+)")


class MissingKeyError(ValueError):
    pass


class ConfigError(MissingKeyError):
    """A model setting is malformed. The CLIs report it like a missing key."""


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


def is_claude(model_id: str) -> bool:
    return model_id.startswith(("anthropic/", "claude-"))


def is_google_ai(model_id: str) -> bool:
    return model_id.startswith(GOOGLE_AI_PREFIX)


def catalog_id(model_id: str) -> str:
    """The OpenRouter id whose prices stand for `model_id`'s: a proxy for a `google-ai/` id."""
    if is_google_ai(model_id):
        return "google/" + model_id.removeprefix(GOOGLE_AI_PREFIX)
    return openrouter_id(model_id)


def openrouter_id(model_id: str) -> str:
    """OpenRouter's id for `model_id`: a bare Claude id gets the `anthropic/` form."""
    m = _BARE_CLAUDE.fullmatch(model_id)
    return f"anthropic/{m[1]}-{m[2]}.{m[3]}" if m else model_id


def anthropic_id(model_id: str) -> str:
    """The Anthropic API's id for `model_id`: anthropic/claude-sonnet-5.5 is claude-sonnet-5-5."""
    if not model_id.startswith("anthropic/"):
        return model_id
    return model_id.removeprefix("anthropic/").replace(".", "-")


def check_key(model_id: str) -> None:
    """Raise `MissingKeyError` if no key is set for the endpoint `model_id` would use."""
    if not is_claude(model_id) and "/" not in model_id:
        raise ConfigError(
            f"{model_id!r} is not a model id: use an OpenRouter id such as "
            "openai/gpt-6.2-sol, or a Claude id such as anthropic/claude-sonnet-5.5"
        )
    if is_google_ai(model_id):
        if not model_id.removeprefix(GOOGLE_AI_PREFIX):
            raise ConfigError(
                "google-ai/ needs a Gemini model id after it, e.g. google-ai/gemini-4-hydrogen"
            )
        if not os.environ.get("GEMINI_API_KEY"):
            raise MissingKeyError(NO_GEMINI_KEY.format(model=model_id))
        return
    if os.environ.get("OPENROUTER_API_KEY"):
        return
    if not is_claude(model_id):
        raise MissingKeyError(NO_OPENROUTER_KEY.format(model=model_id))
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        raise MissingKeyError(MISSING_KEY)


def make_model(
    model_id: str,
    effort: str = "medium",
    max_tokens: int = 16_000,
    prices: Prices | None = None,
    ledger: RunLedger | None = None,
) -> BudgetedModel:
    """`model_id` on its endpoint, recording every call and enforcing the daily cap.

    The id is never replaced by a setting: only the key decides the endpoint, and a Claude
    id is only rewritten into the form that endpoint uses. `prices` (USD per Mtok) cost the
    calls whose endpoint reports no cost. Raises `MissingKeyError` (or `ConfigError`) before
    any call.
    """
    check_key(model_id)
    try:
        cap = daily_cap()
    except ValueError as e:
        raise ConfigError(str(e)) from None
    key = os.environ.get("OPENROUTER_API_KEY")
    inner: models.Model
    provider = OPENROUTER if key else "anthropic"
    if is_google_ai(model_id):
        inner = OpenAICompatModel(
            model_id.removeprefix(GOOGLE_AI_PREFIX),
            api_key=os.environ.get("GEMINI_API_KEY", ""),
            base_url=GOOGLE_AI_BASE_URL,
            max_tokens=max_tokens,
            reasoning_effort=effort or None,
            provider=GOOGLE_AI,
        )
        provider = GOOGLE_AI
    elif is_claude(model_id):
        if cap is not None and prices is None:
            # Claude's endpoints report tokens but no cost, so the cap would count nothing.
            raise ConfigError("STEWARD_LIVE_DAILY_USD is set: pass prices for Claude models")
        name = openrouter_id(model_id) if key else anthropic_id(model_id)
        inner = claude_model(name, effort=effort, max_tokens=max_tokens)
    else:
        inner = OpenAICompatModel(
            model_id,
            api_key=key or "",
            base_url=DEFAULT_BASE_URL,
            max_tokens=max_tokens,
            reasoning_effort=effort or None,
        )
        provider = OPENROUTER
    return BudgetedModel(inner, ledger or ledger_at(), cap, prices, provider)


def describe(model: models.Model) -> str:
    """Which endpoint and whose key a run uses: only the key's last 4 characters."""
    inner = model.model if isinstance(model, BudgetedModel) else model
    key = os.environ.get("OPENROUTER_API_KEY")
    if isinstance(inner, OpenAICompatModel):
        var = "GEMINI_API_KEY" if inner.provider == GOOGLE_AI else "OPENROUTER_API_KEY"
        tail = os.environ.get(var, "")[-4:]
        line = f"{inner.host} chat completions, {var} ending ...{tail}"
        line += f", model {model.name}"
    elif key:
        line = f"Claude via OpenRouter, OPENROUTER_API_KEY ending ...{key[-4:]}, model {model.name}"
    else:
        line = f"Claude via Anthropic (ANTHROPIC_API_KEY), model {model.name}"
    if isinstance(model, BudgetedModel) and model.cap_usd is not None:
        line += f", daily cap ${model.cap_usd:.2f}"
    return line
