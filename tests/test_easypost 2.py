"""EasyPost trackers and the package watcher, with a fake transport only (no network, no key)."""

from __future__ import annotations

import base64
import io
import json
import urllib.error
from datetime import date
from typing import Any

import pytest

from steward.integrations.easypost import EasyPostError, EasyPostTracker, Shipment, check_key
from steward.integrations.tracking import (
    DELAYED,
    DELIVERED,
    OUT_FOR_DELIVERY,
    PROBLEM,
    PackageWatcher,
    alert_text,
    classify,
    status_text,
    steward_question,
)

KEY = "EZTKfake0test0key0value"
TODAY = date(2026, 12, 9)


def tracker(code: str = "EZ3000000003", status: str = "out_for_delivery", **extra: Any) -> dict:
    return {
        "id": "trk_" + code.lower(),
        "object": "Tracker",
        "mode": "test",
        "tracking_code": code,
        "carrier": "USPS",
        "status": status,
        "status_detail": extra.pop("status_detail", status),
        "est_delivery_date": extra.pop("est", "2026-12-09T15:00:00Z"),
        "public_url": "https://track.easypost.com/djE6dHJrXzEyMw",
        "tracking_details": [
            {
                "message": "Departed facility",
                "datetime": "2026-12-08T06:00:00Z",
                "tracking_location": {"city": "SOUTH SAN FRANCISCO"},
            },
            {
                "message": "Out for delivery",
                "datetime": "2026-12-09T07:30:00Z",
                "tracking_location": {"city": "STANFORD", "state": "CA"},
            },
        ],
        **extra,
    }


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class Transport:
    """A fake urlopen: records each request and answers from a script (a dict, or an HTTP status)."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.requests: list[Any] = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, int):
            body = io.BytesIO(json.dumps({"error": {"message": f"bad key {KEY}"}}).encode())
            raise urllib.error.HTTPError(request.full_url, answer, "nope", {}, body)
        if isinstance(answer, Exception):
            raise answer
        return Response(json.dumps(answer).encode())


def client(transport: Transport, sleeps: list[float] | None = None) -> EasyPostTracker:
    return EasyPostTracker(
        KEY, urlopen=transport, sleep=(sleeps if sleeps is not None else []).append
    )


# --- The client ---------------------------------------------------------------------------------


def test_create_posts_the_code_and_carrier_with_basic_auth_and_parses_the_tracker():
    transport = Transport(tracker())
    shipment = client(transport).create("EZ3000000003", "USPS")
    (request,) = transport.requests
    assert (
        request.get_method() == "POST"
        and request.full_url == "https://api.easypost.com/v2/trackers"
    )
    assert json.loads(request.data) == {
        "tracker": {"tracking_code": "EZ3000000003", "carrier": "USPS"}
    }
    auth = request.get_header("Authorization")
    assert auth == "Basic " + base64.b64encode(f"{KEY}:".encode()).decode()
    assert shipment == Shipment(
        id="trk_ez3000000003",
        code="EZ3000000003",
        carrier="USPS",
        status="out_for_delivery",
        status_detail="out_for_delivery",
        est_delivery_date="2026-12-09",
        last_message="Out for delivery",
        last_time="2026-12-09T07:30:00Z",
        last_city="STANFORD",
        public_url="https://track.easypost.com/djE6dHJrXzEyMw",
    )
    assert shipment.label == "USPS …0003"


def test_create_without_a_carrier_leaves_it_to_easypost():
    transport = Transport(tracker())
    client(transport).create("EZ3000000003")
    assert json.loads(transport.requests[0].data) == {"tracker": {"tracking_code": "EZ3000000003"}}


def test_get_reads_one_tracker_by_id():
    transport = Transport(tracker("EZ4000000004", "delivered"))
    shipment = client(transport).get("trk_ez4000000004")
    request = transport.requests[0]
    assert request.get_method() == "GET" and request.data is None
    assert request.full_url == "https://api.easypost.com/v2/trackers/trk_ez4000000004"
    assert shipment.status == "delivered"


def test_a_sparse_or_odd_tracker_still_parses():
    odd = {
        "id": "trk_1",
        "tracking_code": "9400100000000000000000",
        "status": "Out For Delivery",
        "est_delivery_date": None,
        "tracking_details": None,
        "public_url": "javascript:alert(1)",
    }
    s = Shipment.from_tracker(odd)
    assert (s.status, s.carrier, s.est_delivery_date, s.last_message, s.public_url) == (
        "out_for_delivery",
        "",
        "",
        "",
        "",
    )
    assert Shipment.from_tracker({"id": "trk_2", "tracking_code": "X1234"}).status == "unknown"


def test_bad_ids_codes_and_carriers_never_reach_the_network():
    transport = Transport()
    c = client(transport)
    for call in (
        lambda: c.get("../addresses"),
        lambda: c.get("trk_1/../../x"),
        lambda: c.create("EZ3/../x"),
        lambda: c.create("EZ3000000003", "US PS"),
    ):
        with pytest.raises(ValueError):
            call()
    assert transport.requests == []


@pytest.mark.parametrize("key", ["EZAKproduction0key", "sk_live_123", "ezTKlowercase", " "])
def test_only_a_test_key_is_accepted_and_the_refusal_never_quotes_it(key):
    with pytest.raises(ValueError) as e:
        EasyPostTracker(key, urlopen=Transport())
    if key.strip():
        assert "test key" in str(e.value) and key not in str(e.value)
    assert check_key(" EZTKok ") == "EZTKok"


def test_from_env_needs_the_key(monkeypatch):
    monkeypatch.delenv("EASYPOST_TEST_API_KEY", raising=False)
    with pytest.raises(ValueError, match="not set"):
        EasyPostTracker.from_env()
    monkeypatch.setenv("EASYPOST_TEST_API_KEY", "EZAKproduction0key")
    with pytest.raises(ValueError, match="test key"):
        EasyPostTracker.from_env()


def test_errors_name_the_method_and_status_and_never_the_key():
    network = urllib.error.URLError(OSError(f"can't reach with {KEY}"))
    errors = []
    for answer in (422, 401, network, ["not", "a", "tracker"]):
        with pytest.raises(EasyPostError) as e:
            client(Transport(answer)).create("EZ3000000003", "USPS")
        errors.append(e.value)
    assert [str(e) for e in errors] == [
        "easypost trackers.create: HTTP 422",
        "easypost trackers.create: HTTP 401",
        "easypost trackers.create: network error (OSError)",
        "easypost trackers.create: the reply wasn't a tracker",
    ]
    for e in errors:
        assert KEY not in f"{e} {e!r} {e.__cause__} {e.__context__} {e.args}"
    assert KEY not in repr(client(Transport()))


def test_429_and_5xx_are_retried_at_most_twice():
    sleeps: list[float] = []
    transport = Transport(429, 503, tracker())
    assert client(transport, sleeps).get("trk_1").status == "out_for_delivery"
    assert len(transport.requests) == 3 and sleeps == [1.0, 2.0]

    transport = Transport(500, 502, 503, tracker())
    with pytest.raises(EasyPostError, match="HTTP 503"):
        client(transport).get("trk_1")
    assert len(transport.requests) == 3

    transport = Transport(404, tracker())
    with pytest.raises(EasyPostError, match="HTTP 404"):
        client(transport).get("trk_1")
    assert len(transport.requests) == 1  # a 4xx other than 429 is final


# --- The watcher --------------------------------------------------------------------------------


class FakeTrackers:
    """create/get from a dict of trackers by code; tests change `status` between polls."""

    def __init__(self) -> None:
        self.by_code: dict[str, dict[str, Any]] = {}
        self.created: list[tuple[str, str | None]] = []
        self.broken: set[str] = set()

    def set(self, code: str, status: str, **extra: Any) -> None:
        self.by_code[code] = tracker(code, status, **extra)

    def create(self, tracking_code: str, carrier: str | None = None) -> Shipment:
        self.created.append((tracking_code, carrier))
        self.by_code.setdefault(tracking_code, tracker(tracking_code, "pre_transit"))
        return Shipment.from_tracker(self.by_code[tracking_code])

    def get(self, tracker_id: str) -> Shipment:
        if tracker_id in self.broken:
            raise EasyPostError("trackers.get", 503)
        code = next(c for c, t in self.by_code.items() if t["id"] == tracker_id)
        return Shipment.from_tracker(self.by_code[code])


def watcher(tmp_path, fake=None):
    fake = fake or FakeTrackers()
    return PackageWatcher(fake, tmp_path / "tracking.json", today=lambda: TODAY), fake


def kinds(changes) -> list[tuple[str, str]]:
    return [(c.shipment.code, c.kind) for c in changes]


def test_in_transit_to_out_for_delivery_then_delivered(tmp_path):
    w, fake = watcher(tmp_path)
    fake.set("EZ2000000002", "in_transit")
    assert w.add("EZ2000000002").kind == ""  # on its way: nothing to say yet
    assert fake.created == [("EZ2000000002", "USPS")]  # test codes default to USPS
    assert w.poll_once() == []
    fake.set("EZ2000000002", "out_for_delivery")
    (change,) = w.poll_once()
    assert change.kind == OUT_FOR_DELIVERY and not change.problem
    assert (
        alert_text(change, TODAY)
        == "Your package (USPS …0002) is out for delivery, expected today."
    )
    assert w.poll_once() == []  # said once
    fake.set("EZ2000000002", "delivered")
    (change,) = w.poll_once()
    assert change.kind == DELIVERED
    assert alert_text(change, TODAY) == "Your package (USPS …0002) was delivered in Stanford."


@pytest.mark.parametrize(
    ("status", "detail", "words"),
    [
        ("failure", "failure", "couldn't be delivered"),
        ("return_to_sender", "return", "is being returned to the sender"),
        ("in_transit", "delivery_exception", "The carrier reports: delivery exception."),
    ],
)
def test_failure_return_and_an_exception_are_problems(tmp_path, status, detail, words):
    w, fake = watcher(tmp_path)
    fake.set("EZ2000000002", "in_transit")
    w.add("EZ2000000002")
    fake.set("EZ2000000002", status, status_detail=detail)
    (change,) = w.poll_once()
    assert change.kind == PROBLEM and change.problem
    assert words in alert_text(change, TODAY)
    assert steward_question(change, TODAY).startswith("My package EZ2000000002 from USPS ")
    assert steward_question(change, TODAY).endswith(". What are my options?")


def test_a_later_estimate_is_a_delay_and_an_earlier_one_is_not(tmp_path):
    w, fake = watcher(tmp_path)
    fake.set("EZ2000000002", "in_transit", est="2026-12-10")
    w.add("EZ2000000002")
    fake.set("EZ2000000002", "in_transit", est="2026-12-12T00:00:00Z")
    (change,) = w.poll_once()
    assert change.kind == DELAYED and change.problem
    assert alert_text(change, TODAY) == (
        "Your package (USPS …0002) is delayed: now expected Sat Dec 12 (it was tomorrow)."
    )
    assert steward_question(change, TODAY) == (
        "My package EZ2000000002 from USPS is delayed (now expected Sat Dec 12). "
        "What are my options?"
    )
    fake.set("EZ2000000002", "in_transit", est="2026-12-11")
    (change,) = w.poll_once()
    assert change.kind == ""  # earlier is good news: a change, but no alert


def test_a_first_read_that_is_already_a_problem_says_so():
    first = Shipment.from_tracker(tracker("EZ6000000006", "failure"))
    assert classify(None, first) == PROBLEM
    assert classify(None, Shipment.from_tracker(tracker("EZ1000000001", "pre_transit"))) == ""
    assert classify(first, first) == ""  # nothing new


def test_a_tracker_that_fails_to_read_keeps_its_state_and_the_rest_go_on(tmp_path):
    w, fake = watcher(tmp_path)
    for code in ("EZ1000000001", "EZ2000000002"):
        fake.set(code, "in_transit")
        w.add(code)
    fake.broken.add("trk_ez1000000001")
    fake.set("EZ2000000002", "out_for_delivery")
    assert kinds(w.poll_once()) == [("EZ2000000002", OUT_FOR_DELIVERY)]
    assert w.find("EZ1000000001").status == "in_transit"


def test_watched_packages_and_their_state_survive_a_restart(tmp_path):
    w, fake = watcher(tmp_path)
    fake.set("EZ2000000002", "in_transit")
    w.add("ez2000000002")
    fake.set("EZ3000000003", "out_for_delivery")
    w.add("EZ3000000003")
    saved = json.loads((tmp_path / "tracking.json").read_text())
    assert [p["code"] for p in saved["packages"]] == ["EZ2000000002", "EZ3000000003"]

    again, _ = watcher(tmp_path, fake)
    assert again.packages() == w.packages()
    assert again.poll_once() == []  # the saved state is the baseline: no repeat alerts
    assert again.remove("ez3000000003").code == "EZ3000000003"
    assert [s.code for s in watcher(tmp_path, fake)[0].packages()] == ["EZ2000000002"]
    assert again.remove("EZ9999999999") is None


def test_a_broken_file_starts_empty(tmp_path):
    (tmp_path / "tracking.json").write_text("{not json")
    assert watcher(tmp_path)[0].packages() == []


def test_status_words():
    def text(status, **extra):
        return status_text(Shipment.from_tracker(tracker("EZ1000000001", status, **extra)), TODAY)

    assert text("pre_transit", est="2026-12-10") == (
        "Your package (USPS …0001) is waiting for the carrier to pick it up, expected tomorrow."
    )
    assert text("in_transit", est="") == "Your package (USPS …0001) is on its way."
    assert text("unknown", est="") == "Your package (USPS …0001) has no tracking updates yet."
    assert text("something_new", est="") == "Your package (USPS …0001) has status something new."
