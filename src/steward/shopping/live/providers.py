"""Choosing a search provider: one of SerpApi, Serper and SearchAPI.io, or a chain of them.

`search_from_env` reads `.env`:
- `STEWARD_SEARCH_PROVIDER`: `serpapi`, `serper`, `searchapi` or `auto`. Unset, it's the first
  provider in the order whose key is set.
- `STEWARD_SEARCH_ORDER`: the order for `auto` (default `serpapi,serper,searchapi`).
- `SERPAPI_API_KEY`, `SERPER_API_KEY`, `SEARCHAPI_API_KEY`: each provider's key.
- `STEWARD_SERPAPI_MONTHLY_CAP`: SerpApi's billed searches allowed this month (`search.py`).

With `auto` and more than one key set, `ChainSearch` searches with the first provider until it
fails for good (refused key, out of searches or credits, the monthly cap, or unreachable), then
the next one, for the rest of the process. Every `SearchProvider` call works on the chain.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from steward.sandbox.world import ServiceError
from steward.shopping.live import search as serpapi
from steward.shopping.live import searchapi, serper
from steward.shopping.live.search import (
    DEFAULT_CACHE,
    Record,
    SearchHit,
    SearchProvider,
    SerpApiSearch,
    StoreOffer,
)
from steward.shopping.live.searchapi import SearchApiSearch
from steward.shopping.live.serper import SerperSearch

PROVIDER_ENV = "STEWARD_SEARCH_PROVIDER"
ORDER_ENV = "STEWARD_SEARCH_ORDER"
NAMES = ("serpapi", "serper", "searchapi")
PROVIDERS = (*NAMES, "auto")
DEFAULT_ORDER = NAMES
SHOWN = {"serpapi": "SerpApi", "serper": "Serper", "searchapi": "SearchAPI.io"}
KEYS = {"serpapi": serpapi.KEY_ENV, "serper": serper.KEY_ENV, "searchapi": searchapi.KEY_ENV}
MISSING = {
    "serpapi": serpapi.MISSING_KEY,
    "serper": serper.MISSING_KEY,
    "searchapi": searchapi.MISSING_KEY,
}

# Errors that mean a provider can't search now, so the chain moves to the next one.
_FALL_BACK = {"bad_key", "rate_limited", "unreachable", "search_quota"}
_DEAD: set[str] = set()  # providers the chain has left: they stay left for the process
_LOCK = threading.Lock()


def _should_fall_back(e: ServiceError) -> bool:
    return e.code in _FALL_BACK or "out of searches" in e.message.casefold()


class ChainSearch:
    """Providers in order: each until it fails for good, then the next. Offers tokens go to the
    first provider still in use that handles them (SerpApi's own tokens only to SerpApi)."""

    def __init__(
        self,
        providers: Sequence[SearchProvider],
        dead: set[str] | None = None,
        say: Callable[[str], None] = lambda line: print(line, file=sys.stderr),
    ) -> None:
        if not providers:
            raise ValueError("a chain needs at least one provider")
        self.providers = list(providers)
        self.dead = _DEAD if dead is None else dead
        self.say = say
        self.answering = self.active.provider  # the provider of the latest call
        self._asked: dict[str, SearchProvider] = {}

    @property
    def live(self) -> list[SearchProvider]:
        return [p for p in self.providers if p.provider not in self.dead]

    @property
    def active(self) -> SearchProvider:
        live = self.live
        return live[0] if live else self.providers[-1]

    @property
    def provider(self) -> str:
        return self.active.provider

    @property
    def billed(self) -> int:
        return sum(p.billed for p in self.providers)

    @property
    def record(self) -> Record | None:
        return self.providers[0].record

    @record.setter
    def record(self, hook: Record | None) -> None:
        for p in self.providers:
            p.record = hook

    def search(self, query: str) -> list[SearchHit]:
        return self._try(self.live, lambda p: p.search(query))

    def offers(self, token: str) -> list[StoreOffer]:
        """Empty when no provider still in use can answer this token."""
        able = [p for p in self.live if p.handles(token)]
        return self._try(able, lambda p: p.offers(token)) if able else []

    def search_request(self, query: str) -> dict[str, str]:
        return self._remember(self.active, self.active.search_request(query))

    def offers_request(self, token: str) -> dict[str, str]:
        p = next((p for p in self.live if p.handles(token)), self.active)
        return self._remember(p, p.offers_request(token))

    def would_bill(self, params: dict[str, str]) -> bool:
        return self._asked.get(_key(params), self.active).would_bill(params)

    def handles(self, token: str) -> bool:
        return any(p.handles(token) for p in self.live)

    def _remember(self, p: SearchProvider, params: dict[str, str]) -> dict[str, str]:
        self._asked[_key(params)] = p
        return params

    def _try(self, candidates: list[SearchProvider], call: Callable[[SearchProvider], Any]) -> Any:
        last: ServiceError | None = None
        for p in candidates:
            if p.provider in self.dead:
                continue
            self.answering = p.provider
            try:
                return call(p)
            except ServiceError as e:
                if not _should_fall_back(e):
                    raise
                self._drop(p, e)
                last = e
        raise ServiceError(
            "no_search_provider",
            "Every search provider has failed for now"
            + (f"; the last said: {last.message}" if last else "."),
        )

    def _drop(self, p: SearchProvider, e: ServiceError) -> None:
        with _LOCK:
            if p.provider in self.dead:
                return
            self.dead.add(p.provider)
        after = self.live
        then = f"using {SHOWN.get(after[0].provider, after[0].provider)}" if after else "none left"
        self.say(
            f"search: {SHOWN.get(p.provider, p.provider)} failed ({e.code}); {then} from now on"
        )


def _key(params: dict[str, str]) -> str:
    return "\x1f".join(f"{k}={v}" for k, v in sorted(params.items()))


def order_from_env() -> list[str]:
    raw = os.environ.get(ORDER_ENV, "").strip()
    if not raw:
        return list(DEFAULT_ORDER)
    order: list[str] = []
    for name in (x.strip().casefold() for x in raw.split(",")):
        if name not in NAMES:
            raise ValueError(f"{ORDER_ENV}={raw!r}: use names from {', '.join(NAMES)}")
        if name not in order:
            order.append(name)
    return order


def _refuse(*_: Any) -> Any:
    raise RuntimeError("a dry run makes no search calls")


def _client(name: str, cache_dir: Path | None, offline: bool) -> SearchProvider | None:
    """The provider's client, or None without its key. `offline` clients have a stand-in key and
    no transport at all: they can plan (read the cache) but never call."""
    if name == "serpapi":
        if offline:
            return SerpApiSearch(
                "dry-run",
                fetch=_refuse,
                cache_dir=cache_dir,
                monthly_cap=serpapi.monthly_cap_from_env(),
            )
        return SerpApiSearch.from_env(cache_dir=cache_dir)
    if name == "serper":
        if offline:
            return SerperSearch("dry-run", post=_refuse, cache_dir=cache_dir)
        return SerperSearch.from_env(cache_dir=cache_dir)
    if offline:
        return SearchApiSearch("dry-run", fetch=_refuse, cache_dir=cache_dir)
    return SearchApiSearch.from_env(cache_dir=cache_dir)


def chosen(provider: str | None = None) -> tuple[str, list[str]]:
    """The provider asked for (`provider`, else `.env`; "" when unset) and the names to try."""
    choice = provider if provider is not None else os.environ.get(PROVIDER_ENV, "")
    choice = choice.strip().casefold()
    if choice and choice not in PROVIDERS:
        raise ValueError(f"{PROVIDER_ENV}={choice!r}: use one of {', '.join(PROVIDERS)}")
    return choice, [choice] if choice in NAMES else order_from_env()


def search_from_env(
    cache_dir: Path | None = DEFAULT_CACHE,
    provider: str | None = None,
    offline: bool = False,
) -> SearchProvider | None:
    """The search client `.env` asks for (or `provider`, which overrides it), or None when no key
    it could use is set. `offline` builds every provider named, keys or not, unable to call: for
    planning a dry run."""
    choice, names = chosen(provider)
    clients = [c for name in names if (c := _client(name, cache_dir, offline)) is not None]
    if not clients:
        return None
    if choice == "auto" and len(clients) > 1:
        return ChainSearch(clients)
    return clients[0]


def missing_key(provider: str | None = None) -> str:
    """What to set when `search_from_env` finds no key."""
    _, names = chosen(provider)
    if len(names) == 1:
        return MISSING[names[0]]
    return "No search key. Set one of " + ", ".join(KEYS[n] for n in names) + " in .env."
