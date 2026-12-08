"""The package watcher: the trackers the user asked Steward to watch, and what changed.

`add()` makes a tracker and starts watching it; `poll_once()` reads each one again and returns
what changed since the last read. A change is alert-worthy (it has a `kind`) when the package goes
out for delivery or is delivered, when it fails, goes back to the sender or the carrier reports an
exception, or when its estimated delivery date moves later. Failure, return, exception and a later
date are problems: the bridge also asks Steward what the user's options are.

The watched trackers are saved in one JSON file (`runs/tracking.json` in live use), so a restart
keeps them and their last known state. Nothing here reads the wall clock: `today` is injected, and
the caller decides when to poll. The network calls run outside the lock, so `add()` and `remove()`
never wait on a slow poll.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Protocol

from steward.integrations.easypost import Shipment

MAX_WATCHED = 20
PROBLEM_STATUSES = {"failure", "return_to_sender"}
# Words in EasyPost's status_detail that mean something went wrong ("delivery_exception", "lost").
_PROBLEM_DETAIL = re.compile(r"exception|damaged|lost|refused|missorted|undeliverable")
_TEST_CODE = re.compile(r"^EZ\d{10}$")  # EasyPost's test-mode codes, EZ1000000001 to EZ7000000007

OUT_FOR_DELIVERY, DELIVERED, PROBLEM, DELAYED = (
    "out_for_delivery",
    "delivered",
    "problem",
    "delayed",
)
PROBLEMS = {PROBLEM, DELAYED}


class Trackers(Protocol):
    def create(self, tracking_code: str, carrier: str | None = None) -> Shipment: ...

    def get(self, tracker_id: str) -> Shipment: ...


@dataclass(frozen=True)
class Change:
    """One tracker read that differs from the last; `kind` is "" when it isn't worth an alert."""

    shipment: Shipment
    before: Shipment | None
    kind: str

    @property
    def problem(self) -> bool:
        return self.kind in PROBLEMS


def classify(before: Shipment | None, after: Shipment) -> str:
    """The alert kind for going from `before` (None: first seen) to `after`, or ""."""
    was = before.status if before else ""
    if after.status != was:
        if after.status == OUT_FOR_DELIVERY:
            return OUT_FOR_DELIVERY
        if after.status == DELIVERED:
            return DELIVERED
        if after.status in PROBLEM_STATUSES:
            return PROBLEM
    if _problem_detail(after) and not (before and _problem_detail(before)):
        return PROBLEM
    if before and _later(before.est_delivery_date, after.est_delivery_date):
        return DELAYED
    return ""


def _problem_detail(s: Shipment) -> bool:
    return bool(_PROBLEM_DETAIL.search(s.status_detail))


def _later(old: str, new: str) -> bool:
    try:
        return date.fromisoformat(new) > date.fromisoformat(old)
    except ValueError:
        return False  # no estimate before or now, or one we can't read


def default_carrier(code: str, carrier: str | None) -> str | None:
    """EasyPost's test codes are USPS ones; real codes go without, so EasyPost detects it."""
    if carrier:
        return carrier.strip().upper()
    return "USPS" if _TEST_CODE.match(code) else None


# --- Plain words -------------------------------------------------------------------------------


def day_text(iso: str, today: date) -> str:
    """ "today", "tomorrow", or "Thu Dec 10"; "" for no date."""
    try:
        day = date.fromisoformat(iso)
    except ValueError:
        return ""
    if day == today:
        return "today"
    if day == today + timedelta(days=1):
        return "tomorrow"
    return f"{day:%a %b} {day.day}"


_STATUS_WORDS = {
    "pre_transit": "is waiting for the carrier to pick it up",
    "in_transit": "is on its way",
    "out_for_delivery": "is out for delivery",
    "delivered": "was delivered",
    "available_for_pickup": "is ready for pickup",
    "return_to_sender": "is being returned to the sender",
    "failure": "couldn't be delivered",
    "cancelled": "was cancelled",
    "error": "couldn't be tracked",
    "unknown": "has no tracking updates yet",
}
_FINISHED = {"delivered", "return_to_sender", "failure", "cancelled", "error"}


def status_text(s: Shipment, today: date) -> str:
    """ "Your package (USPS …0004) is out for delivery, expected today." """
    words = _STATUS_WORDS.get(s.status, f"has status {s.status.replace('_', ' ')}")
    text = f"Your package ({s.label}) {words}"
    if s.status == "delivered" and s.last_city:
        text += f" in {s.last_city.title()}"
    expected = day_text(s.est_delivery_date, today)
    if expected and s.status not in _FINISHED:
        text += f", expected {expected}"
    text += "."
    if _problem_detail(s) and s.status not in PROBLEM_STATUSES:
        text += f" The carrier reports: {s.status_detail.replace('_', ' ')}."
    return text


def alert_text(change: Change, today: date) -> str:
    s = change.shipment
    if change.kind == DELAYED and change.before is not None:
        was = day_text(change.before.est_delivery_date, today)
        now = day_text(s.est_delivery_date, today)
        return f"Your package ({s.label}) is delayed: now expected {now} (it was {was})."
    return status_text(s, today)


def steward_question(change: Change, today: date) -> str:
    """The message the bridge sends Steward for the user about a problem."""
    s = change.shipment
    carrier = s.carrier or "the carrier"
    if change.kind == DELAYED:
        what = f"is delayed (now expected {day_text(s.est_delivery_date, today)})"
    elif s.status == "return_to_sender":
        what = "is being returned to the sender"
    elif s.status == "failure":
        what = "couldn't be delivered"
    else:
        what = f"has a problem ({s.status_detail.replace('_', ' ') or s.status})"
    return f"My package {s.code} from {carrier} {what}. What are my options?"


# --- The watcher -------------------------------------------------------------------------------


class PackageWatcher:
    def __init__(
        self,
        trackers: Trackers,
        path: Path,
        today: Callable[[], date] = date.today,
        log: Callable[[str], None] = lambda line: None,
    ) -> None:
        self.trackers = trackers
        self.path = path
        self.today = today
        self.log = log
        self._lock = threading.Lock()
        self._watched: dict[str, Shipment] = self._load()  # by tracker id, in the order added

    def packages(self) -> list[Shipment]:
        with self._lock:
            return list(self._watched.values())

    def find(self, code: str) -> Shipment | None:
        code = code.strip().upper()
        with self._lock:
            return next((s for s in self._watched.values() if s.code.upper() == code), None)

    def add(self, code: str, carrier: str | None = None) -> Change:
        """Make a tracker for `code` and watch it. The Change says if it's already alert-worthy
        (`before` is None). Raises ValueError for a bad code or a full list, EasyPostError if the
        call fails."""
        code = code.strip().upper()
        if self.find(code) is None and len(self.packages()) >= MAX_WATCHED:
            raise ValueError(f"you can watch up to {MAX_WATCHED} packages; /untrack one first")
        shipment = self.trackers.create(code, default_carrier(code, carrier))
        if not shipment.id:
            raise ValueError("EasyPost returned no tracker id")
        with self._lock:
            before = self._watched.get(shipment.id)
            self._watched[shipment.id] = shipment
            self._save()
        return Change(shipment, before, classify(before, shipment))

    def remove(self, code: str) -> Shipment | None:
        found = self.find(code)
        if found is None:
            return None
        with self._lock:
            self._watched.pop(found.id, None)
            self._save()
        return found

    def poll_once(self) -> list[Change]:
        """Read every watched tracker again; the reads that differ from the last, in order. A
        tracker that can't be read keeps its last state."""
        changes: list[Change] = []
        for watched in self.packages():
            try:
                fresh = self.trackers.get(watched.id)
            except Exception as e:  # noqa: BLE001 - one tracker's failure never stops the rest
                self.log(f"tracking: couldn't read {watched.label} ({e})")
                continue
            with self._lock:
                before = self._watched.get(watched.id)
                if before is None or fresh == before:
                    continue  # untracked meanwhile, or nothing new
                self._watched[watched.id] = fresh
                self._save()
            if (fresh.status, fresh.status_detail, fresh.est_delivery_date) != (
                before.status,
                before.status_detail,
                before.est_delivery_date,
            ):
                changes.append(Change(fresh, before, classify(before, fresh)))
        return changes

    # --- The file ------------------------------------------------------------------------------

    def _load(self) -> dict[str, Shipment]:
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8")).get("packages") or []
        except (OSError, ValueError, AttributeError):
            return {}
        out: dict[str, Shipment] = {}
        for row in rows:
            if isinstance(row, dict) and row.get("id") and row.get("code"):
                s = Shipment.from_json(row)
                out[s.id] = s
        return out

    def _save(self) -> None:
        rows: list[dict[str, Any]] = [s.to_json() for s in self._watched.values()]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"packages": rows}, indent=1), encoding="utf-8")
        tmp.replace(self.path)
