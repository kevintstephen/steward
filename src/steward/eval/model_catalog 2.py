"""OpenRouter's public model list: a model's token prices and reasoning efforts, for the CLIs.

`GET https://openrouter.ai/api/v1/models` needs no key. Each entry's `pricing` gives USD per
token as strings (`prompt`, `completion`, `input_cache_read`, `input_cache_write`); `Prices`
wants USD per million tokens. Some entries price long prompts higher (`pricing.overrides`); the
base tier is used here, and provider-reported costs, when present, cover the rest.
"""

from __future__ import annotations

import difflib
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from steward.eval.metrics import Prices

MODELS_URL = "https://openrouter.ai/api/v1/models"


class CatalogError(ValueError):
    """The model list couldn't be read, or doesn't list the model or its prices."""


@dataclass(frozen=True)
class ModelInfo:
    id: str
    prices: Prices
    efforts: tuple[str, ...] = ()  # reasoning efforts the model accepts; empty when not listed


def fetch_catalog(url: str = MODELS_URL, timeout: float = 30.0) -> dict[str, Any]:
    """The model list as parsed JSON. Raises `CatalogError` naming the host only."""
    request = urllib.request.Request(url, headers={"User-Agent": "steward"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as e:
        raise CatalogError(f"openrouter.ai returned HTTP {e.code} for the model list") from None
    except (OSError, ValueError) as e:
        raise CatalogError(
            f"couldn't read OpenRouter's model list ({type(e).__name__}); "
            "pass --price-in and --price-out instead"
        ) from None


def lookup(catalog: dict[str, Any], model_id: str) -> ModelInfo:
    """`model_id`'s prices (USD per Mtok) and efforts. Raises `CatalogError` if not listed."""
    entries = {m.get("id"): m for m in catalog.get("data", []) if isinstance(m, dict)}
    entry = entries.get(model_id)
    if entry is None:
        close = difflib.get_close_matches(model_id, [i for i in entries if i], n=3, cutoff=0.6)
        hint = f" Close matches: {', '.join(close)}." if close else ""
        raise CatalogError(f"{model_id!r} is not in OpenRouter's model list.{hint}")
    pricing = entry.get("pricing") or {}
    try:
        per_mtok = {
            field: float(pricing.get(field) or 0) * 1_000_000
            for field in ("prompt", "completion", "input_cache_read", "input_cache_write")
        }
    except (TypeError, ValueError):
        raise CatalogError(f"OpenRouter lists no readable prices for {model_id!r}") from None
    if "prompt" not in pricing or "completion" not in pricing or min(per_mtok.values()) < 0:
        # A router such as openrouter/auto has no fixed price (it lists -1).
        raise CatalogError(f"OpenRouter lists no fixed token prices for {model_id!r}")
    efforts = (entry.get("reasoning") or {}).get("supported_efforts") or ()
    return ModelInfo(
        id=model_id,
        prices=Prices(
            input=round(per_mtok["prompt"], 6),
            output=round(per_mtok["completion"], 6),
            cache_read=round(per_mtok["input_cache_read"], 6),
            cache_write=round(per_mtok["input_cache_write"], 6),
        ),
        efforts=tuple(str(e) for e in efforts),
    )
