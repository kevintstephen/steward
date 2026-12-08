"""A paid-call ledger and a daily spend cap, enforced in the model layer.

`BudgetedModel` wraps any `Model`. Before each call it reads today's spend from the run ledger
and, when `STEWARD_LIVE_DAILY_USD` sets a cap that is reached, refuses with `BudgetExceeded`
without calling the model. After each call it appends one JSON line to the ledger
(`runs/paid-ledger.jsonl`, gitignored): the time, the provider, the model, the usage and the cost. The cost is
the provider's own figure when the endpoint reports one (`usage["cost_usd"]`), otherwise the
token usage at the given prices, otherwise unknown (recorded as null and counted as 0).

Today is the calendar date in America/Los_Angeles. The total is read back from the file, so it
survives restarts and covers every process writing the same ledger; each process reads only the
lines added since its last look. The check comes before a call and the cost is known only
after it, so calls already in flight when the cap is reached still finish.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from steward.agent.model import Model, ModelTurn
from steward.eval.metrics import TOKEN_KINDS, Prices

CAP_VAR = "STEWARD_LIVE_DAILY_USD"
PACIFIC = ZoneInfo("America/Los_Angeles")
# The repository's runs/ folder (src/steward/eval/budget.py is four levels below the root).
LEDGER_PATH = Path(__file__).resolve().parents[3] / "runs" / "paid-ledger.jsonl"


class BudgetExceeded(RuntimeError):
    """Today's paid spend has reached the daily cap; no model call was made."""


class RunLedger:
    """An append-only JSON-lines record of paid calls, with today's total. Thread-safe."""

    def __init__(self, path: Path, clock: Callable[[], datetime] | None = None) -> None:
        self.path = Path(path)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()
        self._offset = 0  # bytes of the file already counted
        self._day: date | None = None
        self._spent = 0.0

    def spent_today(self) -> float:
        """USD recorded today (Pacific time) by every writer of this file."""
        with self._lock:
            return self._read()

    def record(
        self,
        model: str,
        turn: ModelTurn,
        cost_usd: float | None,
        cost_source: str | None,
        provider: str | None = None,
    ) -> dict[str, Any]:
        """Append one call's line and return it; `provider` is left out when unknown."""
        line = {
            "time": self._clock().astimezone(UTC).isoformat(),
            **({"provider": provider} if provider else {}),
            "model": model,
            "response_model": turn.model,
            "stop_reason": turn.stop_reason,
            "usage": {k: int(turn.usage.get(k, 0) or 0) for k in TOKEN_KINDS},
            "cost_usd": cost_usd,
            "cost_source": cost_source,
        }
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(line) + "\n")
        return line

    def _read(self) -> float:
        today = self._clock().astimezone(PACIFIC).date()
        if today != self._day:
            self._day, self._spent, self._offset = today, 0.0, 0
        try:
            with open(self.path, "rb") as f:
                f.seek(self._offset)
                chunk = f.read()
        except FileNotFoundError:
            return self._spent
        # Count complete lines only: another process may be halfway through writing one.
        end = chunk.rfind(b"\n") + 1
        self._offset += end
        for raw in chunk[:end].splitlines():
            try:
                entry = json.loads(raw)
                when = datetime.fromisoformat(entry["time"]).astimezone(PACIFIC).date()
                cost = float(entry.get("cost_usd") or 0.0)
            except (ValueError, KeyError, TypeError):
                continue
            if when == today:
                self._spent += cost
        return self._spent


_LEDGERS: dict[Path, RunLedger] = {}
_LEDGERS_LOCK = threading.Lock()


def ledger_at(path: Path | None = None) -> RunLedger:
    """The process's one `RunLedger` for `path` (default `LEDGER_PATH`), so its writers share a lock."""
    key = Path(path or LEDGER_PATH).resolve()
    with _LEDGERS_LOCK:
        if key not in _LEDGERS:
            _LEDGERS[key] = RunLedger(key)
        return _LEDGERS[key]


def daily_cap() -> float | None:
    """The cap from `STEWARD_LIVE_DAILY_USD` in USD, or None when unset. Raises ValueError."""
    raw = os.environ.get(CAP_VAR, "").strip()
    if not raw:
        return None
    try:
        cap = float(raw)
    except ValueError:
        raise ValueError(f"{CAP_VAR} must be a number of US dollars, not {raw!r}") from None
    if cap < 0:
        raise ValueError(f"{CAP_VAR} can't be negative")
    return cap


def call_cost(usage: dict[str, Any], prices: Prices | None) -> tuple[float | None, str | None]:
    """One call's USD cost and where it came from: "provider", "prices", or (None, None)."""
    reported = usage.get("cost_usd")
    if isinstance(reported, int | float) and not isinstance(reported, bool):
        return float(reported), "provider"
    if prices is not None:
        return prices.cost(usage), "prices"
    return None, None


class BudgetedModel:
    """`model`, recording each call in `ledger` and refusing calls once `cap_usd` is spent today.

    `provider` names the endpoint in the ledger; by default the model's own `provider`, if any.
    """

    def __init__(
        self,
        model: Model,
        ledger: RunLedger,
        cap_usd: float | None = None,
        prices: Prices | None = None,
        provider: str | None = None,
    ) -> None:
        self.model = model
        self.ledger = ledger
        self.cap_usd = cap_usd
        self.prices = prices
        self.provider = provider or getattr(model, "provider", None)

    @property
    def name(self) -> str:
        return self.model.name

    def respond(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> ModelTurn:
        if self.cap_usd is not None:
            spent = self.ledger.spent_today()
            if spent >= self.cap_usd:
                raise BudgetExceeded(
                    f"BudgetExceeded: ${spent:.2f} of the ${self.cap_usd:.2f} daily cap "
                    f"({CAP_VAR}) is spent today, per {self.ledger.path.name}; no call was made."
                )
        turn = self.model.respond(system, messages, tools)
        cost, source = call_cost(turn.usage, self.prices)
        self.ledger.record(self.model.name, turn, cost, source, self.provider)
        return turn
