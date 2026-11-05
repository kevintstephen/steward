"""Each person's own model credentials, from a local `.env`, for the CLIs that call a model.

`load_env()` reads the first `.env` found from the current directory up to the repo root (the
directory with `pyproject.toml`) and sets only variables the shell has not already set, so an
exported key wins and nobody's key is ever committed (`.env` is gitignored; copy `.env.example`).
`${NAME}` in a value expands from the shell or from earlier lines.

Settings use a `STEWARD_` prefix because coding tools (the Claude app, Claude Code, Cursor) set
`ANTHROPIC_BASE_URL` in the shells they open, which would silently override a `.env`:
  STEWARD_API_BASE   an Anthropic-compatible endpoint, e.g. OpenRouter's; unset means Anthropic
  STEWARD_API_KEY    the key for that endpoint (unset base: the SDK's own ANTHROPIC_API_KEY)
  STEWARD_MODEL      default model id
  STEWARD_FALLBACKS  server-side fallbacks, an Anthropic-only beta: default off for another endpoint
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from steward.agent.model import DEFAULT_MODEL

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")
_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_OFF = {"0", "false", "no", "off"}


def find_env(start: Path | None = None) -> Path | None:
    """The nearest `.env` from `start` (default: the current directory) up to the repo root."""
    here = (start or Path.cwd()).resolve()
    for d in (here, *here.parents):
        if (d / ".env").is_file():
            return d / ".env"
        if (d / "pyproject.toml").is_file():
            return None
    return None


def load_env(path: Path | None = None) -> Path | None:
    """Set the variables in `path` (default: `find_env()`) that aren't set yet. Returns the file read."""
    path = path or find_env()
    if path is None:
        return None
    for raw in path.read_text().splitlines():
        m = _LINE.match(raw)
        if not m:
            continue
        name, value = m.groups()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        value = _REF.sub(lambda r: os.environ.get(r.group(1), ""), value)
        os.environ.setdefault(name, value)
    return path


def default_model() -> str:
    return os.environ.get("STEWARD_MODEL") or DEFAULT_MODEL


def _host() -> str:
    return urlparse(os.environ.get("STEWARD_API_BASE", "")).hostname or "api.anthropic.com"


def fallbacks_default() -> bool:
    """Off for a non-Anthropic endpoint (e.g. OpenRouter), unless `STEWARD_FALLBACKS` says otherwise."""
    explicit = os.environ.get("STEWARD_FALLBACKS")
    if explicit:
        return explicit.strip().lower() not in _OFF
    return _host().endswith("anthropic.com")


def make_client() -> Any:
    """An Anthropic SDK client for `STEWARD_API_BASE`, or None to let `ClaudeModel` use the SDK default.

    Raises ValueError when a base is set without `STEWARD_API_KEY`.
    """
    base = os.environ.get("STEWARD_API_BASE")
    if not base:
        return None
    key = os.environ.get("STEWARD_API_KEY")
    if not key:
        raise ValueError(f"STEWARD_API_BASE is {base} but STEWARD_API_KEY is empty: add your key")
    import anthropic

    return anthropic.Anthropic(base_url=base, api_key=key)


def describe_credentials() -> str:
    """One line naming the endpoint and the key's last 4 characters, so a run shows whose key it uses."""
    names = ("STEWARD_API_KEY",) if os.environ.get("STEWARD_API_BASE") else ("ANTHROPIC_API_KEY",)
    for name in names:
        key = os.environ.get(name)
        if key:
            return f"Calling {_host()} with {name} ending ...{key[-4:]}"
    return f"Calling {_host()} with no key set: copy .env.example to .env and add your own"
