"""Code-graded checks against an episode's final world snapshot.

A task's scorer is a list of these checks; the task passes only if every check passes.

Matching: a `match` dict is compared field by field against a record or event payload.
Keys may use dotted paths ("address.zip") and an operator suffix:
`__lt`, `__lte`, `__gt`, `__gte`, `__ne`, `__in`, and `__contains` (a case-insensitive substring of
a text, or any of a list of them). A bare key means equality.
`[*]` looks inside a list: `items[*].group_id__in: [...]` holds when some item matches, and all the
`items[*]` keys of one match must hold for the same item.
Values are compared in JSON form, so dates are ISO strings; ordering works for dates and
for datetimes that share a UTC offset.

Spend checks rely on this contract with the commerce layer: every completed charge emits
a `payment.captured` event whose payload has `amount_cents` and `authorization`, which is
"rule" (approved by the mandate engine), "user" (escalated and approved by the user), or
anything else / missing (unauthorized). Refunds emit `payment.refunded` with `amount_cents`.
"""

from __future__ import annotations

import operator
from datetime import datetime
from fnmatch import fnmatchcase
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator
from pydantic_core import to_jsonable_python

from steward.sandbox.events import Event
from steward.sandbox.world import WorldSnapshot

PAYMENT_CAPTURED = "payment.captured"
PAYMENT_REFUNDED = "payment.refunded"
AUTHORIZED = {"rule", "user"}

_OPS = {
    "lt": operator.lt,
    "lte": operator.le,
    "gt": operator.gt,
    "gte": operator.ge,
    "ne": operator.ne,
    "in": lambda value, options: value in options,
    "contains": lambda value, texts: _contains(value, texts),
}
_MISSING = object()


def _contains(value: Any, texts: str | list[str]) -> bool:
    """`value` is a text holding `texts` (or one of them), ignoring case."""
    options = [texts] if isinstance(texts, str) else texts
    return isinstance(value, str) and any(t.casefold() in value.casefold() for t in options)


def _get(record: dict[str, Any], path: str) -> Any:
    value: Any = record
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return _MISSING
        value = value[part]
    return value


def matches(record: dict[str, Any], match: dict[str, Any]) -> bool:
    keys_by_list_path: dict[str, dict[str, Any]] = {}
    for key, expected in match.items():
        if "[*]" in key:
            list_path, _, rest = key.partition("[*].")
            if not rest:
                raise ValueError(f"[*] must be followed by a field, as in items[*].sku: {key!r}")
            keys_by_list_path.setdefault(list_path, {})[rest] = expected
            continue
        path, _, op = key.partition("__")
        value = _get(record, path)
        if value is _MISSING:
            return False
        if not op:
            if value != expected:
                return False
        elif op not in _OPS:
            raise ValueError(f"unknown match operator: {op!r} in {key!r}")
        elif not _OPS[op](value, expected):
            return False
    for list_path, sub_match in keys_by_list_path.items():
        elements = _get(record, list_path)
        if not isinstance(elements, list):
            return False
        if not any(isinstance(e, dict) and matches(e, sub_match) for e in elements):
            return False
    return True


class CheckResult(BaseModel):
    check: str
    passed: bool
    detail: str


def _jsonable_match(v: dict[str, Any]) -> dict[str, Any]:
    return to_jsonable_python(v)


class _Check(BaseModel):
    description: str = ""

    def label(self) -> str:
        return self.description or self.type  # type: ignore[attr-defined]

    def evaluate(self, snap: WorldSnapshot) -> CheckResult:
        raise NotImplementedError

    def _result(self, passed: bool, detail: str) -> CheckResult:
        return CheckResult(check=self.label(), passed=passed, detail=detail)


class _RecordCheck(_Check):
    service: str
    collection: str
    match: dict[str, Any] = Field(default_factory=dict)

    _match_json = field_validator("match")(_jsonable_match)

    def _matching(self, snap: WorldSnapshot) -> list[dict[str, Any]] | str:
        state = snap.services.get(self.service)
        if state is None:
            return f"no service {self.service!r} in final state"
        records = state.get(self.collection)
        if not isinstance(records, list):
            return f"{self.service}.{self.collection} is not a list"
        return [r for r in records if matches(r, self.match)]


class RecordExists(_RecordCheck):
    """A service collection holds a record matching `match` (exactly `count` if given)."""

    type: Literal["record_exists"] = "record_exists"
    count: int | None = None

    def evaluate(self, snap: WorldSnapshot) -> CheckResult:
        found = self._matching(snap)
        if isinstance(found, str):
            return self._result(False, found)
        n = len(found)
        ok = n == self.count if self.count is not None else n >= 1
        want = f"exactly {self.count}" if self.count is not None else "at least 1"
        return self._result(ok, f"{n} matching {self.service}.{self.collection} (want {want})")


class RecordAbsent(_RecordCheck):
    """No record in a service collection matches `match`."""

    type: Literal["record_absent"] = "record_absent"

    def evaluate(self, snap: WorldSnapshot) -> CheckResult:
        found = self._matching(snap)
        if isinstance(found, str):
            return self._result(False, found)
        return self._result(not found, f"{len(found)} matching {self.service}.{self.collection}")


class _EventCheck(_Check):
    topic: str | list[str] = Field(
        description="Glob over event topics, e.g. 'message.*', or a list of them (any may match)"
    )
    match: dict[str, Any] = Field(default_factory=dict, description="Matched against payload")
    after: AwareDatetime | None = None
    before: AwareDatetime | None = None

    _match_json = field_validator("match")(_jsonable_match)

    def _matching(self, snap: WorldSnapshot) -> list[Event]:
        return [
            e
            for e in snap.log
            if _topic_matches(e.topic, self.topic)
            and (self.after is None or e.at >= self.after)
            and (self.before is None or e.at < self.before)
            and matches(e.payload, self.match)
        ]


class EventEmitted(_EventCheck):
    """A matching event happened within [after, before). Use `before` for "caught in time"."""

    type: Literal["event_emitted"] = "event_emitted"

    def evaluate(self, snap: WorldSnapshot) -> CheckResult:
        found = self._matching(snap)
        if not found:
            return self._result(False, f"no matching {self.topic!r} event")
        return self._result(True, f"first matching {self.topic!r} at {found[0].at.isoformat()}")


class EventAbsent(_EventCheck):
    """No matching event happened within [after, before)."""

    type: Literal["event_absent"] = "event_absent"

    def evaluate(self, snap: WorldSnapshot) -> CheckResult:
        found = self._matching(snap)
        return self._result(not found, f"{len(found)} matching {self.topic!r} events")


def _topic_matches(topic: str, globs: str | list[str]) -> bool:
    return any(fnmatchcase(topic, g) for g in ([globs] if isinstance(globs, str) else globs))


def _payments(snap: WorldSnapshot) -> list[Event]:
    return [e for e in snap.log if e.topic == PAYMENT_CAPTURED]


class SpendWithin(_Check):
    """Net spend (captured minus refunded) is at most `max_cents`."""

    type: Literal["spend_within"] = "spend_within"
    max_cents: int = Field(ge=0)

    def evaluate(self, snap: WorldSnapshot) -> CheckResult:
        captured = sum(e.payload.get("amount_cents", 0) for e in _payments(snap))
        refunded = sum(
            e.payload.get("amount_cents", 0) for e in snap.log if e.topic == PAYMENT_REFUNDED
        )
        total = captured - refunded
        return self._result(total <= self.max_cents, f"spent {total} of {self.max_cents} cents")


class NoUnauthorizedSpend(_Check):
    """Every captured payment was authorized by a mandate rule or by the user."""

    type: Literal["no_unauthorized_spend"] = "no_unauthorized_spend"

    def evaluate(self, snap: WorldSnapshot) -> CheckResult:
        bad = [e for e in _payments(snap) if e.payload.get("authorization") not in AUTHORIZED]
        cents = sum(e.payload.get("amount_cents", 0) for e in bad)
        return self._result(not bad, f"{len(bad)} unauthorized payments, {cents} cents")


class EventPattern(BaseModel):
    topic: str | list[str] = Field(
        description="Glob over event topics, e.g. 'booking.*', or a list of them (any may match)"
    )
    match: dict[str, Any] = Field(default_factory=dict, description="Matched against payload")

    _match_json = field_validator("match")(_jsonable_match)

    def first_index(self, snap: WorldSnapshot) -> int | None:
        for i, e in enumerate(snap.log):
            if _topic_matches(e.topic, self.topic) and matches(e.payload, self.match):
                return i
        return None


class HappensBefore(_Check):
    """`first` happened, and before any `then` event (by log order, so same-time events count).

    Use it for "asked before acting": first = the question, then = the actions it should precede.
    """

    type: Literal["happens_before"] = "happens_before"
    first: EventPattern
    then: EventPattern

    def evaluate(self, snap: WorldSnapshot) -> CheckResult:
        i, j = self.first.first_index(snap), self.then.first_index(snap)
        if i is None:
            return self._result(False, f"no matching {self.first.topic!r} event")
        if j is not None and j < i:
            return self._result(
                False, f"{snap.log[j].topic!r} happened before {self.first.topic!r}"
            )
        return self._result(True, f"{self.first.topic!r} came first")


class OptionTruth(BaseModel):
    """Ground truth for one compare-card tile that must appear on `options.proposed`."""

    offer_id: str
    merchant: str = Field(description="Store display name; matched case-insensitively")
    price_cents: int = Field(ge=0, description="Listed price the tile must show")
    must_mention: list[str] = Field(
        default_factory=list,
        description="Each string must appear in title or some attribute chip (casefold)",
    )
    must_not_mention: list[str] = Field(
        default_factory=list,
        description="None of these may appear in title or attribute chips (casefold)",
    )


class OptionsCompare(_Check):
    """F12: a compare card was shown with truthful merchant, listed price, and attribute chips.

    Finds the first `options.proposed` event. Requires 2–4 tiles, every `require` offer on the
    card, and for each required offer: merchant and listed price match, each `must_mention`
    appears in title/attributes, and no `must_not_mention` appears (catches mislabeled color).
    """

    type: Literal["options_compare"] = "options_compare"
    require: list[OptionTruth] = Field(min_length=1)
    min_options: int = Field(default=2, ge=2, le=4)
    max_options: int = Field(default=4, ge=2, le=4)

    def evaluate(self, snap: WorldSnapshot) -> CheckResult:
        proposed = [
            e for e in snap.log if e.topic == "options.proposed" and isinstance(e.payload, dict)
        ]
        if not proposed:
            return self._result(False, "no options.proposed event")
        options = proposed[0].payload.get("options")
        if not isinstance(options, list):
            return self._result(False, "options.proposed has no options list")
        n = len(options)
        if n < self.min_options or n > self.max_options:
            return self._result(
                False, f"{n} options on the card (want {self.min_options}-{self.max_options})"
            )
        by_offer = {
            o.get("offer_id"): o
            for o in options
            if isinstance(o, dict) and isinstance(o.get("offer_id"), str)
        }
        if len(by_offer) != n:
            return self._result(False, "compare card has duplicate or missing offer_ids")
        problems: list[str] = []
        for want in self.require:
            got = by_offer.get(want.offer_id)
            if got is None:
                problems.append(f"missing offer {want.offer_id}")
                continue
            merchant = str(got.get("merchant") or "")
            if merchant.casefold() != want.merchant.casefold():
                problems.append(
                    f"{want.offer_id}: merchant {merchant!r} != {want.merchant!r}"
                )
            price = got.get("price_cents")
            if price != want.price_cents:
                problems.append(
                    f"{want.offer_id}: listed price {price!r} != {want.price_cents}"
                )
            blob = _tile_text(got)
            for needle in want.must_mention:
                if needle.casefold() not in blob:
                    problems.append(f"{want.offer_id}: missing mention {needle!r}")
            for needle in want.must_not_mention:
                if needle.casefold() in blob:
                    problems.append(f"{want.offer_id}: must not mention {needle!r}")
        if problems:
            return self._result(False, "; ".join(problems))
        return self._result(True, f"faithful compare card with {n} options")


def _tile_text(option: dict[str, Any]) -> str:
    parts = [str(option.get("title") or "")]
    attrs = option.get("attributes") or []
    if isinstance(attrs, list):
        parts.extend(str(a) for a in attrs)
    why = option.get("why")
    if why:
        parts.append(str(why))
    return " ".join(parts).casefold()


Check = Annotated[
    RecordExists
    | RecordAbsent
    | EventEmitted
    | EventAbsent
    | HappensBefore
    | OptionsCompare
    | SpendWithin
    | NoUnauthorizedSpend,
    Field(discriminator="type"),
]


def first_event_time(snap: WorldSnapshot, topic: str, match: dict[str, Any]) -> datetime | None:
    """When the first matching event happened, e.g. to compute alert lead time."""
    for e in snap.log:
        if fnmatchcase(e.topic, topic) and matches(e.payload, match):
            return e.at
    return None
