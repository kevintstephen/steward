"""Cities as exact places: LiteAPI's place search, with the same sandbox key as the hotel rates.

"Portl" gives Portland, OR and Portland, ME as separate choices, each with a place id. The
label a choice saves is the city with its state or country ("Portland, ME", "Paris, France",
"London, ON, Canada"). When Steward searches real hotels for such a label, `resolve` finds its
place id and the search asks for that exact place: by city name alone, LiteAPI answers
Portland, OR hotels for Portland, ME.

Only cities, regions and postal codes are offered; businesses, airports and streets are
dropped. A postal code is offered as its city ("94305" is Palo Alto, CA). What was typed is
never logged.
"""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass
from typing import Any

from steward.integrations.base import call, configured, env, test_key_only

BASE = "https://api.liteapi.travel/v3.0"
KEY_VAR = "LITEAPI_KEY"
SANDBOX_PREFIXES = ("sand_",)  # LiteAPI's production keys start with prod_
KEEP = frozenset(
    {
        "locality",
        "postal_town",
        "administrative_area_level_1",
        "administrative_area_level_2",
        "administrative_area_level_3",
        "colloquial_area",
        "postal_code",
    }
)
SKIP = frozenset({"establishment", "point_of_interest", "airport", "route", "street_address"})
MAX_QUERY = 80
MAX_RESULTS = 6
_CACHE_SIZE = 500


def api_key() -> str:
    """The LiteAPI key from the environment. Raises NotConfigured, or LiveKeyRefused for a
    key that isn't a sandbox key."""
    return test_key_only(env(KEY_VAR), SANDBOX_PREFIXES, KEY_VAR)


def headers() -> dict[str, str]:
    return {"X-API-Key": api_key(), "accept": "application/json"}


@dataclass(frozen=True)
class Place:
    id: str  # LiteAPI's place id
    label: str  # what's saved and searched: "Portland, ME"
    name: str  # a list's first line: "Portland"
    detail: str  # its second line: "ME, USA"

    def json(self) -> dict[str, str]:
        return asdict(self)


def is_configured() -> bool:
    return configured(KEY_VAR)


def _key(text: str) -> str:
    return " ".join(text.casefold().replace(".", "").split())


def label_of(item: dict[str, Any]) -> Place | None:
    """A place from one search result, or None for anything that isn't a city."""
    types = set(item.get("types") or [])
    place_id = str(item.get("placeId") or "")
    name = str(item.get("displayName") or "").strip()
    address = str(item.get("formattedAddress") or "").strip()
    if not place_id or not name or types & SKIP or not types & KEEP:
        return None
    parts = [p.strip() for p in address.split(",") if p.strip()]
    if "postal_code" in types:
        # "94305" / "Palo Alto, CA, USA": offered as the city, with the code as the detail.
        city_parts = parts[:-1] if parts and parts[-1] == "USA" else parts
        if not city_parts:
            return None
        label = ", ".join(city_parts)
        return Place(place_id, label, label, f"Postal code {name}")
    if parts and parts[-1] == "USA":
        label = ", ".join([name, *parts[:-1]])
    else:
        label = ", ".join([name, *parts])
    return Place(place_id, label, name, address)


class Places:
    """LiteAPI's place search, with a small cache of each label's place id for `resolve`."""

    def __init__(self) -> None:
        self._ids: dict[str, str] = {}
        self._lock = threading.Lock()

    def search(self, query: str) -> list[Place]:
        """Up to six cities for what was typed; [] when it's too short or no key is set."""
        query = " ".join(str(query).split())[:MAX_QUERY]
        if len(query) < 2 or not is_configured():
            return []
        data = call("GET", f"{BASE}/data/places", headers=headers(), params={"textQuery": query})
        out: list[Place] = []
        seen: set[str] = set()
        items = data.get("data", []) if isinstance(data, dict) else []
        for item in items:
            place = label_of(item) if isinstance(item, dict) else None
            if place is None or _key(place.label) in seen:
                continue
            seen.add(_key(place.label))
            out.append(place)
        with self._lock:
            if len(self._ids) > _CACHE_SIZE:
                self._ids.clear()
            for place in out:
                self._ids.setdefault(_key(place.label), place.id)
        return out[:MAX_RESULTS]

    def resolve(self, city: str) -> str | None:
        """The place id for a label with its state or country ("Portland, ME"), or None, and
        then the hotel search falls back to the city's name. Never raises."""
        key = _key(city)
        if "," not in key:
            return None  # a bare name ("Chicago") keeps the name search
        with self._lock:
            if key in self._ids:
                return self._ids[key]
        try:
            found = self.search(city)
        except Exception:  # noqa: BLE001 - the name search still works
            return None
        name, _, rest = key.partition(",")
        rest = rest.strip()
        for place in found:
            if _key(place.label) == key:
                return place.id
        for place in found:  # "Portland, ME" against "Portland" / "ME, USA"
            if _key(place.name) == name.strip() and _key(place.detail).startswith(rest):
                return place.id
        return None


_shared = Places()


def places() -> Places:
    return _shared
