"""EasyPost trackers, in test mode only, over the standard library's urllib.

Two calls: `POST /v2/trackers` makes a tracker for a tracking code, and `GET /v2/trackers/<id>`
reads it again. Auth is HTTP Basic with the key as the username and an empty password.

The key (`EASYPOST_TEST_API_KEY`) must be a test key (`EZTK...`). Any other key, a production
`EZAK...` key included, is refused before a request is built, so it is never sent. The key goes
only into the Authorization header: it is never logged, never in a `repr`, and never in an error.
A failed call says which method failed and its HTTP status. 429 and 5xx are retried at most twice.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

KEY_VAR = "EASYPOST_TEST_API_KEY"
TEST_PREFIX = "EZTK"
API = "https://api.easypost.com/v2"
CALL_TIMEOUT = 15.0
RETRIES = 2
BACKOFF = 1.0  # seconds before the first retry; doubled before the second
# EasyPost's tracker ids, as they go into a URL path: no dots or slashes, so never another endpoint.
_TRACKER_ID = re.compile(r"^trk_[A-Za-z0-9]{1,64}$")
_CODE = re.compile(r"^[A-Za-z0-9]{4,40}$")
_CARRIER = re.compile(r"^[A-Za-z0-9_]{2,30}$")


class EasyPostError(Exception):
    """A failed call. Its message names the method and the status only."""

    def __init__(self, method: str, status: int | None, why: str = "") -> None:
        self.method, self.status = method, status
        super().__init__(f"easypost {method}: " + (f"HTTP {status}" if status else why))


def check_key(key: str) -> str:
    """The key, if it's a test key. Raises ValueError (without the key) otherwise."""
    key = (key or "").strip()
    if not key:
        raise ValueError(f"{KEY_VAR} is empty")
    if not key.startswith(TEST_PREFIX):
        raise ValueError(
            f"{KEY_VAR} must be an EasyPost test key (it starts with {TEST_PREFIX}); "
            "production keys are refused and never sent"
        )
    return key


def valid_code(code: str) -> bool:
    return bool(_CODE.match(code or ""))


def valid_carrier(carrier: str) -> bool:
    return bool(_CARRIER.match(carrier or ""))


@dataclass(frozen=True)
class Shipment:
    """What Steward knows about one tracker: its status and its last scan event."""

    id: str
    code: str
    carrier: str = ""
    status: str = "unknown"
    status_detail: str = ""
    est_delivery_date: str = ""  # ISO date (YYYY-MM-DD), or "" if the carrier gave none
    last_message: str = ""
    last_time: str = ""
    last_city: str = ""
    public_url: str = ""

    @property
    def label(self) -> str:
        """A short name for messages: "USPS …0004"."""
        return f"{self.carrier or 'package'} …{self.code[-4:]}"

    def to_json(self) -> dict[str, str]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Shipment:
        fields = cls.__dataclass_fields__
        return cls(**{k: str(v) for k, v in data.items() if k in fields and v is not None})

    @classmethod
    def from_tracker(cls, tracker: dict[str, Any]) -> Shipment:
        """Parse an EasyPost Tracker object, defensively: any field may be missing or null."""
        details = [d for d in tracker.get("tracking_details") or [] if isinstance(d, dict)]
        # Events come oldest first; sort anyway, since an ISO time sorts as text.
        details.sort(key=lambda d: str(d.get("datetime") or ""))
        last = details[-1] if details else {}
        where = last.get("tracking_location") or {}
        url = str(tracker.get("public_url") or "")
        return cls(
            id=str(tracker.get("id") or ""),
            code=str(tracker.get("tracking_code") or ""),
            carrier=str(tracker.get("carrier") or ""),
            status=_word(tracker.get("status")) or "unknown",
            status_detail=_word(tracker.get("status_detail")),
            est_delivery_date=str(tracker.get("est_delivery_date") or "")[:10],
            last_message=str(last.get("message") or "")[:200],
            last_time=str(last.get("datetime") or ""),
            last_city=str(where.get("city") or "") if isinstance(where, dict) else "",
            public_url=url if url.startswith("https://") else "",
        )


def _word(value: Any) -> str:
    """A status string in EasyPost's snake_case form: "Out for delivery" -> "out_for_delivery"."""
    return re.sub(r"[\s-]+", "_", str(value or "").strip().lower())


class EasyPostTracker:
    """The two tracker calls. Tests pass a fake `urlopen` and `sleep`."""

    def __init__(
        self,
        key: str,
        urlopen: Callable[..., Any] = urllib.request.urlopen,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.__auth = "Basic " + base64.b64encode(f"{check_key(key)}:".encode()).decode()
        self._urlopen = urlopen
        self._sleep = sleep

    @classmethod
    def from_env(cls) -> EasyPostTracker:
        key = os.environ.get(KEY_VAR, "").strip()
        if not key:
            raise ValueError(f"{KEY_VAR} is not set")
        return cls(key)

    def __repr__(self) -> str:
        return "EasyPostTracker(key=<hidden>)"

    def create(self, tracking_code: str, carrier: str | None = None) -> Shipment:
        code = tracking_code.strip()
        if not valid_code(code):
            raise ValueError("a tracking code is 4 to 40 letters and digits")
        body: dict[str, Any] = {"tracking_code": code}
        if carrier:
            if not valid_carrier(carrier):
                raise ValueError("a carrier is a short name like USPS or UPS")
            body["carrier"] = carrier
        return Shipment.from_tracker(self._call("trackers.create", "POST", "/trackers", body))

    def get(self, tracker_id: str) -> Shipment:
        if not _TRACKER_ID.match(tracker_id or ""):
            raise ValueError("not an EasyPost tracker id")
        return Shipment.from_tracker(self._call("trackers.get", "GET", f"/trackers/{tracker_id}"))

    def _call(
        self, method: str, verb: str, path: str, tracker: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        data = None if tracker is None else json.dumps({"tracker": tracker}).encode()
        headers = {"Authorization": self.__auth, "User-Agent": "steward"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(RETRIES + 1):
            request = urllib.request.Request(API + path, data=data, headers=headers, method=verb)
            # Each failure is raised after its `except` block, so it carries no `__context__`:
            # the original exception could quote the request.
            error: EasyPostError | None = None
            try:
                with self._urlopen(request, timeout=CALL_TIMEOUT) as response:
                    out = json.loads(response.read() or b"{}")
            except urllib.error.HTTPError as e:
                if (e.code == 429 or e.code >= 500) and attempt < RETRIES:
                    self._sleep(BACKOFF * 2**attempt)
                    continue
                error = EasyPostError(method, e.code)
            except (urllib.error.URLError, OSError) as e:
                # URLError's reason can be another exception; its type is enough to say what happened.
                reason = getattr(e, "reason", e)
                error = EasyPostError(method, None, f"network error ({type(reason).__name__})")
            except ValueError:
                error = EasyPostError(method, None, "the reply wasn't JSON")
            if error is not None:
                raise error
            if not isinstance(out, dict) or out.get("object") not in (None, "Tracker"):
                raise EasyPostError(method, None, "the reply wasn't a tracker")
            return out
        raise AssertionError("unreachable")
