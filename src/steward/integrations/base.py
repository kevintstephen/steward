"""What every integration shares: reading keys, calling a provider, and refusing live keys.

Keys come only from the environment and never appear in an error: a failed call names the
provider's host and status, and any header value echoed back in the provider's reply is
blanked out. HTTP goes through `urllib.request`, so there's no extra dependency.
"""

from __future__ import annotations

import json as jsonlib
import os
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

TIMEOUT = 15.0
MAX_ERROR_TEXT = 200


class NotConfigured(RuntimeError):
    """A required environment variable is missing. The message names it, never a value."""


class ProviderError(RuntimeError):
    """A provider call failed. The message has the host, the status and a short reply, never a key."""


class LiveKeyRefused(RuntimeError):
    """A live or production key where only a test or sandbox key is allowed."""


def env(name: str, required: bool = True) -> str:
    value = os.environ.get(name, "").strip()
    if required and not value:
        raise NotConfigured(f"{name} is not set")
    return value


def configured(*names: str) -> bool:
    return all(os.environ.get(n, "").strip() for n in names)


def test_key_only(value: str, allowed_prefixes: tuple[str, ...], what: str) -> str:
    """Refuse a key that isn't a test or sandbox key, by its documented prefix."""
    if not value.startswith(allowed_prefixes):
        raise LiveKeyRefused(
            f"{what} must be a test key (starting with {' or '.join(allowed_prefixes)}): "
            "Steward never moves real money or makes real bookings"
        )
    return value


test_key_only.__test__ = False  # type: ignore[attr-defined]  # not a pytest test


def _scrub(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    return " ".join(text.split())[:MAX_ERROR_TEXT]


def call(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json: Any = None,
    params: dict[str, Any] | None = None,
    timeout: float = TIMEOUT,
) -> Any:
    """One HTTP call; the JSON reply back (or its text, or None when empty).

    Raises ProviderError for an unreachable host or a status of 400 and up. The error never
    includes the URL, the request body or a header value.
    """
    host = urlsplit(url).hostname or "the provider"
    headers = dict(headers or {})
    secrets = [v for v in headers.values() if len(v) >= 8]
    if params:
        url = f"{url}?{urlencode(params)}"
    body = None
    if json is not None:
        body = jsonlib.dumps(json).encode()
        headers.setdefault("Content-Type", "application/json")
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except HTTPError as e:
        try:
            reply = e.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - the status alone is enough
            reply = ""
        raise ProviderError(f"{host} said {e.code}: {_scrub(reply, secrets)}") from None
    except (OSError, ValueError) as e:  # URLError, timeouts, refused connections, bad URLs
        raise ProviderError(f"couldn't reach {host}: {type(e).__name__}") from None
    if not raw:
        return None
    text = raw.decode("utf-8", "replace")
    try:
        return jsonlib.loads(text)
    except ValueError:
        return text
